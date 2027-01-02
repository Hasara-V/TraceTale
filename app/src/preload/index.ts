// The small bridge between the window and the main process.
// The window can ask for engine status, named allow-listed engine calls and
// adding files. It never receives the token, the port or the API key.

import { contextBridge, ipcRenderer, IpcRendererEvent, webUtils } from 'electron'

export interface EngineStatus {
  state: 'starting' | 'connected' | 'stopped'
  message: string
}

export interface Clarification {
  question: string
  answer: string
  family?: string // set when TraceTale's code asked about an unclear word
  word?: string
}

export interface AskBody {
  question: string
  clarifications?: Clarification[]
  remember?: boolean // keep the meaning of an unclear word for this workspace
}

/** 4E: one driver analysis. Names must come from the options the engine lists; the engine checks them. */
export interface DriverBody {
  table: string
  measure: { kind: string; column?: string; late?: string; due?: string; compare?: string; value?: string }
  date: { table: string; column: string; path: unknown[] }
  split: { table: string; column: string; path: unknown[] }
  period_a: string
  period_b: string
}

export type EngineRequestName =
  | 'health'
  | 'llmTest'
  | 'workspace'
  | 'tablePreview'
  | 'tableProfile'
  | 'tableRemove'
  | 'joins'
  | 'explain'
  | 'clean'
  | 'cleanDiscard'
  | 'cleanUndo'
  | 'query'
  | 'queryTables'
  | 'ask'
  | 'askRun'
  | 'askContext'
  | 'meaningForget'
  | 'driverOptions'
  | 'drivers'
  | 'job'
  | 'jobCancel'

const api = {
  engineStatus: (): Promise<EngineStatus | null> => ipcRenderer.invoke('engine:status'),
  engineRequest: (
    name: EngineRequestName,
    params?: Record<string, string>,
    body?: { findings: string[] } | { sql: string } | AskBody | DriverBody
  ): Promise<unknown> =>
    ipcRenderer.invoke('engine:request', name, params ?? {}, body),
  // Opens a save dialog in the main process. The window never chooses or sees a path before the user does.
  saveCleaned: (tableId: string): Promise<unknown> => ipcRenderer.invoke('cleaner:save', tableId),
  onEngineStatus: (callback: (s: EngineStatus) => void): (() => void) => {
    const listener = (_e: IpcRendererEvent, s: EngineStatus): void => callback(s)
    ipcRenderer.on('engine:status', listener)
    return () => ipcRenderer.removeListener('engine:status', listener)
  },
  pickFiles: (): Promise<unknown> => ipcRenderer.invoke('workspace:pick-files'),
  // Dropped files: only their paths go to the main process, which checks them before the engine reads them.
  addDroppedFiles: (files: File[]): Promise<unknown> =>
    ipcRenderer.invoke('workspace:add-paths', Array.from(files).map((f) => webUtils.getPathForFile(f)))
}

export type TraceTaleApi = typeof api

contextBridge.exposeInMainWorld('tracetale', api)
