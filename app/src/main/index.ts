import { app, BrowserWindow, dialog, ipcMain, IpcMainInvokeEvent, shell } from 'electron'
import { appendFileSync, mkdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { Engine, engineCommand, EngineStatus } from './engine'
import { ALLOWED_FILE_EXTENSIONS, allowedFile, checkBody, resolveRoute } from './routes'
import { registerSandboxScheme, Sandbox, SandboxRun } from './sandbox'

registerSandboxScheme() // must happen before 'ready'

const DEV_URL = process.env['ELECTRON_RENDERER_URL']
const RENDERER_FILE = path.join(__dirname, '../renderer/index.html')

let win: BrowserWindow | null = null
let engine: Engine | null = null
let sandbox: Sandbox | null = null
let quitting = false
let engineStopped = false

const logDir = path.join(app.getPath('userData'), 'logs')
function log(line: string): void {
  const stamped = `${new Date().toISOString()} ${line}`
  if (!app.isPackaged) console.log(stamped)
  try {
    mkdirSync(logDir, { recursive: true })
    appendFileSync(path.join(logDir, 'main.log'), stamped + '\n')
  } catch {
    // Logging must never stop the app.
  }
}

function sendStatus(s: EngineStatus): void {
  // During quit the window can already be destroyed; then there is nobody to tell.
  if (!win || win.isDestroyed() || win.webContents.isDestroyed()) return
  win.webContents.send('engine:status', s)
}

// IPC is accepted only from our own page.
function fromOurPage(event: IpcMainInvokeEvent): boolean {
  const url = event.senderFrame?.url ?? ''
  return DEV_URL ? url.startsWith(DEV_URL) : url.startsWith('file://') && url.includes('/renderer/index.html')
}

function createWindow(): void {
  win = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 900,
    minHeight: 560,
    title: 'TraceTale',
    backgroundColor: '#f6f7f9',
    show: false,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      spellcheck: false
    }
  })
  win.once('ready-to-show', () => win?.show())
  // The hidden sandbox window also counts as a window, so quit when the main one closes.
  win.on('closed', () => {
    win = null
    app.quit()
  })

  // No new windows, no navigation away from the app. External links open in the browser.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) void shell.openExternal(url)
    return { action: 'deny' }
  })
  win.webContents.on('will-navigate', (e) => e.preventDefault())
  win.webContents.on('render-process-gone', (_e, details) => log(`main: renderer gone (${details.reason})`))

  if (DEV_URL) void win.loadURL(DEV_URL)
  else void win.loadFile(RENDERER_FILE)
}

// Adding files: paths come from the file dialog (main process) or from a drop
// (the preload reads the dropped file's path). Each one is checked here first.
async function addFiles(paths: unknown[]): Promise<unknown> {
  const good: string[] = []
  const rejected: string[] = []
  for (const p of paths.slice(0, 50)) {
    let isFile = false
    try {
      isFile = typeof p === 'string' && statSync(p).isFile()
    } catch {
      isFile = false
    }
    if (allowedFile(p) && isFile) good.push(p)
    else rejected.push(typeof p === 'string' ? path.basename(p) : 'unknown item')
  }
  const errors = rejected.map((n) => `${n}: not a CSV, Excel, Parquet or SQLite file.`)
  if (!good.length || !engine) return { ok: false, errors }
  const res = await engine.request({ method: 'POST', path: '/workspace/files', timeoutMs: 10_000 }, { paths: good })
  return { ok: res.ok, errors, ...(res.body as object) }
}

// Test-only hooks for app/scripts/sandbox_tests.mjs. Reachable from the main
// process only (never from a web page), and only when TRACETALE_TEST=1 is set.
function exposeTestHooks(): void {
  log('main: test hooks enabled (TRACETALE_TEST=1)')
  const hooks = {
    sandboxRun: (job: SandboxRun) => sandbox!.run(job),
    sandboxBlocked: () => [...sandbox!.blocked],
    enginePort: () => engine!.listeningPort,
    addFiles: (paths: string[]) => addFiles(paths),
    engineGet: async (p: string) => (await engine!.request({ method: 'GET', path: p, timeoutMs: 30_000 })).body,
    tableBytes: async (tableId: string) => (await engine!.requestBytes('GET', `/tables/${tableId}/arrow`)).bytes,
    checkOutput: async (tableId: string, bytes: ArrayBuffer) =>
      (await engine!.requestBytes('POST', `/tables/${tableId}/sandbox-output`, bytes)).json
  }
  Object.assign(globalThis, { __tt: hooks })
}

function killEngineNow(): void {
  engine?.kill()
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (win) {
      if (win.isMinimized()) win.restore()
      win.focus()
    }
  })

  ipcMain.handle('engine:status', (event) => (fromOurPage(event) ? engine?.status : null))
  ipcMain.handle('engine:request', async (event, name: unknown, params: unknown, body: unknown) => {
    if (!fromOurPage(event)) return { ok: false, message: 'Request refused.' }
    const route = resolveRoute(name, params)
    if (!route || !engine) return { ok: false, message: 'Unknown request.' }
    const checked = checkBody(route, body)
    if (checked === null) return { ok: false, message: 'Request refused.' }
    return (await engine.request(route, checked)).body
  })

  // Save a cleaned table. The path comes only from the save dialog here, never from the window.
  ipcMain.handle('cleaner:save', async (event, tableId: unknown) => {
    if (!fromOurPage(event) || !win || !engine) return { ok: false, message: 'Request refused.' }
    const route = resolveRoute('tablePreview', { tableId })
    if (!route) return { ok: false, message: 'Request refused.' }
    const tables = ((await engine.request({ method: 'GET', path: '/workspace', timeoutMs: 10_000 })).body as {
      tables?: { id: string; source_path: string }[]
    }).tables
    const table = tables?.find((t) => t.id === tableId)
    if (!table) return { ok: false, message: 'That table is not in the workspace.' }
    const src = path.parse(table.source_path)
    const picked = await dialog.showSaveDialog(win, {
      title: 'Save the cleaned table as a new file',
      defaultPath: path.join(src.dir, `${src.name}_cleaned.csv`),
      filters: [{ name: 'CSV file', extensions: ['csv'] }]
    })
    if (picked.canceled || !picked.filePath) return { ok: true, cancelled: true }
    if (path.resolve(picked.filePath).toLowerCase() === path.resolve(table.source_path).toLowerCase()) {
      return { ok: false, message: 'TraceTale never overwrites an original file. Choose a new file name.' }
    }
    const res = await engine.request(
      { method: 'POST', path: `/tables/${encodeURIComponent(String(tableId))}/clean/save`, timeoutMs: 300_000 },
      { path: picked.filePath }
    )
    return res.body
  })

  ipcMain.handle('workspace:pick-files', async (event) => {
    if (!fromOurPage(event) || !win || !engine) return { ok: false, errors: ['Request refused.'] }
    const picked = await dialog.showOpenDialog(win, {
      title: 'Add files to the workspace',
      properties: ['openFile', 'multiSelections'],
      filters: [{ name: 'Data files', extensions: [...ALLOWED_FILE_EXTENSIONS] }]
    })
    if (picked.canceled || !picked.filePaths.length) return { ok: true, cancelled: true }
    return addFiles(picked.filePaths)
  })

  ipcMain.handle('workspace:add-paths', async (event, paths: unknown) => {
    if (!fromOurPage(event) || !engine || !Array.isArray(paths)) return { ok: false, errors: ['Request refused.'] }
    return addFiles(paths)
  })

  app.whenReady().then(() => {
    log(`main: starting TraceTale ${app.getVersion()} (packaged=${app.isPackaged})`)
    createWindow()
    engine = new Engine(engineCommand(app.isPackaged, app.getAppPath(), process.resourcesPath), sendStatus, log)
    void engine.start()
    const sandboxRoot = app.isPackaged
      ? path.join(process.resourcesPath, 'sandbox')
      : path.join(app.getAppPath(), 'sandbox')
    sandbox = new Sandbox(sandboxRoot, path.join(__dirname, '../preload/sandbox.js'), log)
    if (process.env['TRACETALE_TEST'] === '1') exposeTestHooks()
  })

  app.on('window-all-closed', () => app.quit())

  // Quit can be requested several times (window closed, all windows closed).
  // Every request waits until the engine has really stopped; only then does the app exit.
  app.on('before-quit', (e) => {
    sandbox?.dispose()
    if (engineStopped || !engine) return
    e.preventDefault()
    if (quitting) return // already stopping; this request waits for the same stop
    quitting = true
    engine
      .stop()
      .catch((err: Error) => log(`main: error while stopping engine: ${err.message}`))
      .finally(() => {
        engineStopped = true
        log('main: engine stopped, quitting')
        app.quit()
      })
  })

  // Last-resort cleanup if the main process exits or crashes. The engine also
  // stops by itself when its stdin pipe closes or this process disappears.
  process.on('exit', killEngineNow)
  // The smoke test fails on any "main: unhandled" line in the log.
  process.on('unhandledRejection', (reason) => {
    log(`main: unhandled rejection: ${reason instanceof Error ? (reason.stack ?? reason.message) : String(reason)}`)
  })
  process.on('uncaughtException', (err) => {
    log(`main: crash: ${err.stack ?? err.message}`)
    killEngineNow()
    process.exit(1)
  })
}
