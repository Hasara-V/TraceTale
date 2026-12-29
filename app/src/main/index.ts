import { app, BrowserWindow, ipcMain, IpcMainInvokeEvent, shell } from 'electron'
import { appendFileSync, mkdirSync } from 'node:fs'
import path from 'node:path'
import { Engine, engineCommand, EngineStatus } from './engine'
import { resolveRoute } from './routes'

const DEV_URL = process.env['ELECTRON_RENDERER_URL']
const RENDERER_FILE = path.join(__dirname, '../renderer/index.html')

let win: BrowserWindow | null = null
let engine: Engine | null = null
let quitting = false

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
    width: 960,
    height: 640,
    minWidth: 640,
    minHeight: 420,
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
  ipcMain.handle('engine:request', async (event, name: unknown) => {
    if (!fromOurPage(event)) return { ok: false, message: 'Request refused.' }
    const route = resolveRoute(name)
    if (!route || !engine) return { ok: false, message: 'Unknown request.' }
    return (await engine.request(route)).body
  })

  app.whenReady().then(() => {
    log(`main: starting TraceTale ${app.getVersion()} (packaged=${app.isPackaged})`)
    createWindow()
    engine = new Engine(engineCommand(app.isPackaged, app.getAppPath(), process.resourcesPath), sendStatus, log)
    void engine.start()
  })

  app.on('window-all-closed', () => app.quit())

  app.on('before-quit', (e) => {
    if (quitting || !engine) return
    e.preventDefault()
    quitting = true
    engine
      .stop()
      .catch((err: Error) => log(`main: error while stopping engine: ${err.message}`))
      .finally(() => {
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
