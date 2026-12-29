// The Python sandbox: Pyodide (Python compiled to WebAssembly) in a worker,
// inside a hidden window with its own session.
//
// Walls, from the outside in:
//   1. Own in-memory session: every http/https/ws/file request is cancelled
//      (and logged), all permissions are denied.
//   2. SANDBOX_CSP on every response: no network, no JavaScript eval.
//   3. Chromium's renderer sandbox: no Node, no file system.
//   4. Pyodide's file system is in memory; PC files do not exist inside it.
//   5. A fresh worker for every run, stopped at the time limit.

import { BrowserWindow, MessageChannelMain, MessagePortMain, protocol, session, Session } from 'electron'
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { SANDBOX_CSP } from './csp'
import { resolveSandboxFile, SANDBOX_SCHEME } from './sandbox-paths'

export const SANDBOX_MAX_INPUT_BYTES = 200 * 1024 * 1024
const PARTITION = 'tracetale-sandbox' // no "persist:" prefix: nothing is written to disk

const MIME: Record<string, string> = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.mjs': 'text/javascript',
  '.wasm': 'application/wasm',
  '.json': 'application/json',
  '.zip': 'application/zip',
  '.whl': 'application/zip'
}

export interface SandboxRun {
  code: string
  input?: ArrayBuffer | null
  timeoutMs?: number
}

export interface SandboxResult {
  ok: boolean
  error?: string
  errorType?: string
  stdout?: string
  output?: ArrayBuffer | null
  ms?: number
}

// Must run before app 'ready'.
export function registerSandboxScheme(): void {
  protocol.registerSchemesAsPrivileged([
    { scheme: SANDBOX_SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true } }
  ])
}

export class Sandbox {
  private win: BrowserWindow | null = null
  private port: MessagePortMain | null = null
  private ready: Promise<void> | null = null
  private pending = new Map<number, (r: SandboxResult) => void>()
  private nextId = 1
  private queue: Promise<unknown> = Promise.resolve()
  readonly blocked: string[] = [] // requests the session cancelled (for tests and the log)

  constructor(
    private readonly root: string,
    private readonly preload: string,
    private readonly log: (line: string) => void
  ) {}

  private configureSession(): Session {
    const ses = session.fromPartition(PARTITION)
    ses.webRequest.onBeforeRequest({ urls: ['<all_urls>'] }, (details, callback) => {
      // Only the sandbox's own bundled files; everything else (http, https, ws, file, ...) is cancelled.
      if (details.url.startsWith(`${SANDBOX_SCHEME}://app/`)) {
        callback({})
        return
      }
      this.blocked.push(details.url.slice(0, 200))
      this.log(`sandbox: blocked request to ${details.url.slice(0, 120)}`)
      callback({ cancel: true })
    })
    ses.setPermissionRequestHandler((_wc, _perm, callback) => callback(false))
    ses.setPermissionCheckHandler(() => false)
    if (!ses.protocol.isProtocolHandled(SANDBOX_SCHEME)) {
      ses.protocol.handle(SANDBOX_SCHEME, (request) => {
        const file = resolveSandboxFile(this.root, request.url)
        if (!file || !existsSync(file)) return new Response('Not found', { status: 404 })
        return new Response(readFileSync(file), {
          headers: {
            'Content-Type': MIME[path.extname(file)] ?? 'application/octet-stream',
            'Content-Security-Policy': SANDBOX_CSP,
            'Cache-Control': 'no-store'
          }
        })
      })
    }
    return ses
  }

  private start(): Promise<void> {
    if (this.ready) return this.ready
    this.ready = new Promise<void>((resolve, reject) => {
      if (!existsSync(path.join(this.root, 'pyodide', 'pyodide.mjs'))) {
        reject(new Error('Sandbox files are missing. Run "node scripts/fetch_pyodide.mjs" in the app folder.'))
        return
      }
      const ses = this.configureSession()
      const win = new BrowserWindow({
        show: false,
        webPreferences: {
          session: ses,
          preload: this.preload,
          sandbox: true,
          contextIsolation: true,
          nodeIntegration: false,
          webSecurity: true,
          spellcheck: false,
          backgroundThrottling: false
        }
      })
      this.win = win
      win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
      win.webContents.on('will-navigate', (e) => e.preventDefault())
      win.webContents.on('console-message', (e) => this.log(`sandbox page: ${e.message.slice(0, 300)}`))
      win.webContents.on('render-process-gone', (_e, details) => {
        this.log(`sandbox: process gone (${details.reason})`)
        const reason = details.reason === 'oom' ? 'The sandbox ran out of memory.' : `The sandbox stopped (${details.reason}).`
        this.failAll(reason)
        this.reset()
      })
      win.webContents.once('did-finish-load', () => {
        const { port1, port2 } = new MessageChannelMain()
        this.port = port1
        port1.on('message', (e) => this.onMessage(e.data))
        port1.start()
        win.webContents.postMessage('sandbox-port', null, [port2])
        resolve()
      })
      win.webContents.once('did-fail-load', (_e, code, desc) => reject(new Error(`sandbox page failed to load: ${code} ${desc}`)))
      void win.loadURL(`${SANDBOX_SCHEME}://app/index.html`)
    })
    this.ready.catch(() => this.reset())
    return this.ready
  }

  private onMessage(msg: unknown): void {
    if (!msg || typeof msg !== 'object') return
    const m = msg as { type?: string; id?: number; result?: SandboxResult; text?: string }
    if (m.type === 'log' && typeof m.text === 'string') this.log(`sandbox: ${m.text.slice(0, 300)}`)
    if (m.type === 'result' && typeof m.id === 'number') {
      const done = this.pending.get(m.id)
      if (done && m.result && typeof m.result === 'object') {
        this.pending.delete(m.id)
        done(m.result)
      }
    }
  }

  private failAll(error: string): void {
    for (const [, done] of this.pending) done({ ok: false, error, errorType: 'SandboxStopped' })
    this.pending.clear()
  }

  private reset(): void {
    this.port?.close()
    this.port = null
    if (this.win && !this.win.isDestroyed()) this.win.destroy()
    this.win = null
    this.ready = null
  }

  /** Run Python code. One run at a time; each run gets a fresh Python worker. */
  run(job: SandboxRun): Promise<SandboxResult> {
    const next = this.queue.then(() => this.runNow(job))
    this.queue = next.catch(() => undefined)
    return next
  }

  private async runNow(job: SandboxRun): Promise<SandboxResult> {
    if (job.input && job.input.byteLength > SANDBOX_MAX_INPUT_BYTES) {
      return { ok: false, errorType: 'TooLarge', error: `The table is too large for the sandbox (limit ${SANDBOX_MAX_INPUT_BYTES / 1024 ** 2} MB).` }
    }
    try {
      await this.start()
    } catch (err) {
      return { ok: false, errorType: 'SandboxStartFailed', error: (err as Error).message }
    }
    const id = this.nextId++
    const timeoutMs = Math.min(Math.max(job.timeoutMs ?? 20_000, 1_000), 300_000)
    // Hard backstop in the main process, in case the sandbox page itself hangs.
    const backstopMs = timeoutMs + 60_000
    return new Promise<SandboxResult>((resolve) => {
      const timer = setTimeout(() => {
        if (this.pending.delete(id)) {
          this.log('sandbox: page did not answer; restarting it')
          this.reset()
          resolve({ ok: false, errorType: 'Timeout', error: 'The sandbox did not answer and was restarted.' })
        }
      }, backstopMs)
      this.pending.set(id, (r) => {
        clearTimeout(timer)
        resolve(r)
      })
      // MessagePortMain can only transfer ports, so the table bytes are copied (at most 200 MB).
      this.port!.postMessage({ type: 'run', id, code: String(job.code), input: job.input ?? null, timeoutMs })
    })
  }

  dispose(): void {
    this.failAll('The app is closing.')
    this.reset()
  }
}
