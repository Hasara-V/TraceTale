// Starts, talks to and stops the Python engine.
// The token and port stay in this process; the window never sees them.

import { ChildProcess, spawn, spawnSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { existsSync } from 'node:fs'
import path from 'node:path'
import { createInterface } from 'node:readline'
import { authHeaders, EngineRoute } from './routes'

export type EngineState = 'starting' | 'connected' | 'stopped'

export interface EngineStatus {
  state: EngineState
  message: string
}

interface EngineCommand {
  command: string
  args: string[]
  cwd: string
}

const READY_TIMEOUT_MS = 30_000

export function engineCommand(packaged: boolean, appPath: string, resourcesPath: string): EngineCommand {
  const parent = ['--parent-pid', String(process.pid)]
  if (packaged) {
    const dir = path.join(resourcesPath, 'engine')
    return { command: path.join(dir, 'tracetale-engine.exe'), args: parent, cwd: dir }
  }
  // Development: appPath is the app/ folder; the venv and engine package are one level up.
  const repo = path.resolve(appPath, '..')
  return {
    command: path.join(repo, '.venv', 'Scripts', 'python.exe'),
    args: ['-m', 'engine.main', ...parent],
    cwd: repo
  }
}

export class Engine {
  private child: ChildProcess | null = null
  private token = ''
  private port = 0
  private stopping = false
  status: EngineStatus = { state: 'stopped', message: 'Engine not started.' }

  constructor(
    private readonly cmd: EngineCommand,
    private readonly onStatus: (s: EngineStatus) => void,
    private readonly log: (line: string) => void
  ) {}

  private setStatus(state: EngineState, message: string): void {
    this.status = { state, message }
    this.onStatus(this.status)
  }

  async start(): Promise<void> {
    if (!existsSync(this.cmd.command)) {
      this.setStatus('stopped', `Engine not found at ${this.cmd.command}. Reinstall TraceTale.`)
      return
    }
    this.setStatus('starting', 'Starting engine…')
    this.token = randomBytes(32).toString('base64url')
    const startedAt = Date.now()

    const child = spawn(this.cmd.command, this.cmd.args, {
      cwd: this.cmd.cwd,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      env: { ...process.env, PYTHONUNBUFFERED: '1', PYTHONDONTWRITEBYTECODE: '1' }
    })
    this.child = child
    // Token goes through stdin, never the command line, environment or a URL.
    // stdin stays open: the engine exits when it closes (also if this process dies).
    child.stdin!.write(this.token + '\n')

    createInterface({ input: child.stderr! }).on('line', (l) => this.log(l))

    try {
      this.port = await new Promise<number>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('engine did not report READY in 30 s')), READY_TIMEOUT_MS)
        const rl = createInterface({ input: child.stdout! })
        rl.on('line', (line) => {
          const m = /^READY (\d+)$/.exec(line.trim())
          if (m) {
            clearTimeout(timer)
            resolve(Number(m[1]))
          }
        })
        child.once('exit', (code) => {
          clearTimeout(timer)
          reject(new Error(`engine exited during start (code ${code})`))
        })
        child.once('error', (err) => {
          clearTimeout(timer)
          reject(err)
        })
      })
    } catch (err) {
      this.log(`main: engine start failed: ${(err as Error).message}`)
      this.setStatus('stopped', `The engine could not start: ${(err as Error).message}.`)
      this.kill()
      return
    }

    child.once('exit', (code) => {
      this.child = null
      if (!this.stopping) {
        this.log(`main: engine exited unexpectedly (code ${code})`)
        this.setStatus('stopped', `The engine stopped unexpectedly (code ${code}). Restart TraceTale.`)
      }
    })

    const health = await this.request({ method: 'GET', path: '/health', timeoutMs: 5_000 })
    if (health.ok) {
      this.log(`main: engine ready in ${Date.now() - startedAt} ms`)
      this.setStatus('connected', 'Engine connected')
    } else {
      this.setStatus('stopped', 'The engine started but did not answer its health check.')
    }
  }

  async request(
    route: EngineRoute,
    body?: unknown
  ): Promise<{ ok: boolean; status: number; body: unknown }> {
    if (!this.child || !this.port) {
      return { ok: false, status: 0, body: { ok: false, message: 'The engine is not running.' } }
    }
    try {
      const res = await fetch(`http://127.0.0.1:${this.port}${route.path}`, {
        method: route.method,
        headers: { ...authHeaders(this.token), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(route.timeoutMs)
      })
      return { ok: res.ok, status: res.status, body: await res.json() }
    } catch (err) {
      const timedOut = (err as Error).name === 'TimeoutError'
      return {
        ok: false,
        status: 0,
        body: { ok: false, message: timedOut ? 'The engine took too long to answer.' : 'Could not reach the engine.' }
      }
    }
  }

  /** Binary request (Arrow table bytes to or from the engine). Main process only. */
  async requestBytes(
    method: 'GET' | 'POST',
    path: string,
    body?: ArrayBuffer
  ): Promise<{ ok: boolean; bytes?: ArrayBuffer; json?: unknown; message?: string }> {
    if (!this.child || !this.port) return { ok: false, message: 'The engine is not running.' }
    try {
      const res = await fetch(`http://127.0.0.1:${this.port}${path}`, {
        method,
        headers: authHeaders(this.token),
        body: body ? new Uint8Array(body) : undefined,
        signal: AbortSignal.timeout(120_000)
      })
      const type = res.headers.get('content-type') ?? ''
      if (type.includes('json')) {
        const json = await res.json()
        return { ok: res.ok, json, message: (json as { message?: string }).message }
      }
      return { ok: res.ok, bytes: await res.arrayBuffer() }
    } catch (err) {
      return { ok: false, message: `Could not reach the engine: ${(err as Error).message}` }
    }
  }

  get listeningPort(): number {
    return this.port
  }

  async stop(): Promise<void> {
    this.stopping = true
    const child = this.child
    if (!child) return
    const started = Date.now()
    const exited = new Promise<'exited'>((resolve) => child.once('exit', () => resolve('exited')))
    await this.request({ method: 'POST', path: '/shutdown', timeoutMs: 1_000 })
    // Finish as soon as the engine exits; 3 s is only the limit before a hard kill.
    let timer: NodeJS.Timeout | undefined
    const timeout = new Promise<'timeout'>((resolve) => {
      timer = setTimeout(() => resolve('timeout'), 3_000)
    })
    const outcome = await Promise.race([exited, timeout])
    clearTimeout(timer)
    if (outcome === 'timeout') this.kill()
    this.log(`main: engine ${outcome === 'exited' ? 'exited' : 'killed after 3 s limit'} in ${Date.now() - started} ms`)
    this.setStatus('stopped', 'Engine stopped.')
  }

  // Synchronous, so it also works from process 'exit' handlers.
  kill(): void {
    const pid = this.child?.pid
    if (pid && this.child?.exitCode === null) {
      spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true })
    }
    this.child = null
  }
}
