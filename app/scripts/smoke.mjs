// Smoke test for the real app window.
//
//   node scripts/smoke.mjs [--exe <path to TraceTale.exe>] [--kill] [--test-ai] [--runs N]
//
// Without --exe it runs the built (not packaged) app from out/ with the venv engine.
// --kill     force-kills Electron instead of closing it, to prove the engine still stops.
// --test-ai  clicks "Test AI connection" once (a real Gemini call) and prints the message.
// Exits 1 if anything fails, including a leftover engine process.

import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { _electron as electron } from 'playwright-core'

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const argv = process.argv.slice(2)
const exe = argv.includes('--exe') ? argv[argv.indexOf('--exe') + 1] : null
const kill = argv.includes('--kill')
const testAi = argv.includes('--test-ai')
const runs = argv.includes('--runs') ? Number(argv[argv.indexOf('--runs') + 1]) : 1

function engineProcesses() {
  // Packaged engine by name, dev engine by its command line. Prints only PID and name.
  const ps = `Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'tracetale-engine.exe' -or ($_.Name -eq 'python.exe' -and $_.CommandLine -like '*engine.main*') } | ForEach-Object { "$($_.ProcessId) $($_.Name)" }`
  const r = spawnSync('powershell', ['-NoProfile', '-Command', ps], { encoding: 'utf8' })
  return r.stdout.split(/\r?\n/).filter(Boolean)
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// Main-process log (no secrets are ever written to it).
const mainLog = path.join(process.env.APPDATA, 'TraceTale', 'logs', 'main.log')
const logSize = () => (existsSync(mainLog) ? statSync(mainLog).size : 0)
const logSince = (offset) => (existsSync(mainLog) ? readFileSync(mainLog).subarray(offset).toString('utf8') : '')
const UNHANDLED = /unhandled|uncaught|main: crash|main: error/i
let failed = false
const fail = (msg) => {
  failed = true
  console.log(`FAIL: ${msg}`)
}

const before = engineProcesses()
if (before.length) fail(`engine processes already running before start: ${before.join(', ')}`)

for (let run = 1; run <= runs; run++) {
  const t0 = Date.now()
  const logStart = logSize()
  const appOutput = []
  const app = exe
    ? await electron.launch({ executablePath: exe, args: [] })
    : await electron.launch({ args: ['.'], cwd: appDir })
  const proc = app.process()
  proc.stdout?.on('data', (d) => appOutput.push(String(d)))
  proc.stderr?.on('data', (d) => appOutput.push(String(d)))
  const page = await app.firstWindow()
  page.on('pageerror', (err) => fail(`run ${run}: page error: ${err.message}`))
  let probing = false // our own blocked-fetch probe is expected to log CSP errors
  page.on('console', (msg) => msg.type() === 'error' && !probing && fail(`run ${run}: page console error: ${msg.text()}`))
  try {
    await page.getByText('Engine connected').waitFor({ timeout: 60_000 })
    console.log(`run ${run}: "Engine connected" after ${Date.now() - t0} ms`)
  } catch {
    fail(`run ${run}: never showed "Engine connected": ${await page.getByTestId('engine-status').innerText()}`)
  }

  if (run === 1) {
    // What the page can see: only the bridge functions, and no network access.
    probing = true
    const probe = await page.evaluate(async () => {
      const keys = Object.keys(window.tracetale).sort()
      let fetchBlocked = false
      try {
        await fetch('http://127.0.0.1:1/')
      } catch {
        fetchBlocked = true
      }
      return { keys, hasRequire: typeof window.require !== 'undefined', hasProcess: typeof window.process !== 'undefined', fetchBlocked }
    })
    await sleep(200)
    probing = false
    console.log(`page sees bridge: ${probe.keys.join(', ')}`)
    if (probe.keys.join(',') !== 'addDroppedFiles,engineRequest,engineStatus,onEngineStatus,pickFiles,saveCleaned') fail('unexpected bridge functions')
    if (probe.hasRequire || probe.hasProcess) fail('Node APIs are visible in the page')
    if (!probe.fetchBlocked) fail('page could make a network request')
    else console.log('page network request: blocked by CSP')
    const refused = await page.evaluate(() => window.tracetale.engineRequest('shutdown'))
    if (refused?.message !== 'Unknown request.') fail('bridge accepted a name outside the allow-list')
    else console.log('bridge refused "shutdown": yes')
  }

  if (testAi && run === 1) {
    await page.getByRole('button', { name: 'Test AI connection' }).click()
    const result = page.getByTestId('ai-result')
    await result.waitFor({ timeout: 160_000 })
    console.log(`Test AI result: ${(await result.innerText()).replace(/\s+/g, ' ')}`)
  }

  if (kill && run === runs) {
    // app.process() can be a launcher wrapper; ask the app for its real main process id.
    const pid = await app.evaluate(() => process.pid)
    spawnSync('taskkill', ['/PID', String(pid), '/F'])
    console.log(`force-killed Electron main process ${pid} (no cleanup code can run)`)
  } else {
    // Close the window like a user does (window first, then the app quits).
    const closed = app.waitForEvent('close', { timeout: 15_000 })
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await closed
  }

  // The engine checks its parent every 2 s; give it time to notice.
  let left = engineProcesses()
  for (let i = 0; i < 20 && left.length; i++) {
    await sleep(500)
    left = engineProcesses()
  }
  if (left.length) fail(`engine still running after close: ${left.join(', ')}`)
  else console.log(`run ${run}: no engine process left`)

  // Any unhandled error in the main process, its console output or the page fails the test.
  const newLog = logSince(logStart)
  const badLog = newLog.split(/\r?\n/).filter((l) => UNHANDLED.test(l))
  const badOut = appOutput.join('').split(/\r?\n/).filter((l) => UNHANDLED.test(l))
  for (const l of [...badLog, ...badOut]) fail(`run ${run}: ${l.slice(0, 300)}`)
  // SDK request lines are noise (and could one day carry more than we want); they must stay quiet.
  if (/HTTP Request:/.test(newLog)) fail(`run ${run}: SDK "HTTP Request" lines reached main.log`)
  const stopLine = /main: engine (exited|killed after 3 s limit) in (\d+) ms/.exec(newLog)
  if (!(kill && run === runs)) {
    if (!stopLine) fail(`run ${run}: no engine stop line in main.log`)
    else if (stopLine[1] !== 'exited') fail(`run ${run}: engine had to be killed on a normal close`)
    else console.log(`run ${run}: engine exited ${stopLine[2]} ms after shutdown request`)
  }
}

console.log(failed ? 'SMOKE TEST FAILED' : 'SMOKE TEST PASSED')
process.exit(failed ? 1 : 0)
