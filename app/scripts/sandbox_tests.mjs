// Proof tests for the Python sandbox, run against the real app.
//
//   node scripts/sandbox_tests.mjs [--exe <path to TraceTale.exe>] [--only <name>]
//
// Each escape attempt must FAIL inside the sandbox, and the sandbox must keep
// working afterwards. Exits 1 if any test does not behave as expected.

import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { _electron as electron } from 'playwright-core'

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repo = path.resolve(appDir, '..')
const argv = process.argv.slice(2)
const exe = argv.includes('--exe') ? argv[argv.indexOf('--exe') + 1] : null
const only = argv.includes('--only') ? argv[argv.indexOf('--only') + 1] : null

const OLIST = path.join(repo, 'data', 'olist')
const ORDERS = path.join(OLIST, 'olist_orders_dataset.csv')
const mainLog = path.join(process.env.APPDATA, 'TraceTale', 'logs', 'main.log')
const logSize = () => (existsSync(mainLog) ? statSync(mainLog).size : 0)

const env = { ...process.env, TRACETALE_TEST: '1' }
const app = exe
  ? await electron.launch({ executablePath: exe, env })
  : await electron.launch({ args: ['.'], cwd: appDir, env })

// If the app goes away for any reason (window closed, crash), stop at once with one clear message.
let finished = false
function stopBecauseAppClosed() {
  if (finished) return
  finished = true
  console.log('\nSTOPPED: the TraceTale test app closed before the tests finished, so no result was recorded.')
  console.log('Nothing is wrong with the sandbox because of this. Run the tests again.')
  process.exit(2)
}
app.on('close', stopBecauseAppClosed)
app.process().on('exit', stopBecauseAppClosed)
// Asks the app a trivial question; no answer within 3 s means it is gone.
const appGone = () =>
  Promise.race([
    app.evaluate(() => 1).then(() => false, () => true),
    new Promise((r) => setTimeout(() => r(true), 3_000))
  ])

const page = await app.firstWindow()
page.on('close', stopBecauseAppClosed)
// Hide the window and ignore mouse and keyboard, so it cannot be closed or clicked by accident.
await app.evaluate(({ BrowserWindow }) => {
  for (const w of BrowserWindow.getAllWindows()) {
    w.setSkipTaskbar(true)
    w.setIgnoreMouseEvents(true)
    w.setFocusable(false)
    w.hide()
  }
})
await page.getByText('Engine connected').waitFor({ state: 'attached', timeout: 60_000 })
const logStart = logSize()

// Every run starts with an empty workspace (each app start creates a new session database).
const startTables = await app.evaluate(() => globalThis.__tt.engineGet('/workspace'))
if (!Array.isArray(startTables?.tables) || startTables.tables.length !== 0) {
  console.log(`STOPPED: the workspace was not empty at the start (${JSON.stringify(startTables).slice(0, 200)}).`)
  finished = true
  await app.close()
  process.exit(2)
}

const run = (job) => app.evaluate((_e, j) => globalThis.__tt.sandboxRun(j), job)
const port = await app.evaluate(() => globalThis.__tt.enginePort())

let failed = 0
const results = []
async function test(name, fn) {
  if (only && !name.includes(only)) return
  const t0 = Date.now()
  try {
    const detail = await fn()
    results.push(['PASS', name, detail ?? '', Date.now() - t0])
  } catch (err) {
    if (await appGone()) stopBecauseAppClosed() // not a sandbox failure: the app itself is gone
    failed++
    results.push(['FAIL', name, String(err.message ?? err).slice(0, 400), Date.now() - t0])
  }
}
const expect = (cond, msg) => {
  if (!cond) throw new Error(msg)
}
// Run Python that tries something forbidden and reports what happened, as text.
async function attempt(code, timeoutMs = 20_000) {
  const r = await run({ code, timeoutMs })
  expect(r.ok, `sandbox run itself failed: ${r.errorType}: ${(r.error ?? '').slice(-300)}`)
  return (r.stdout ?? '').trim()
}

// ---------------------------------------------------------------- it works

await test('runs Python with pandas and pyarrow, offline', async () => {
  const out = await attempt('import sys, pandas, pyarrow\nprint(sys.version.split()[0], pandas.__version__, pyarrow.__version__, 6 * 7)')
  expect(out.endsWith(' 42'), `unexpected output: ${out}`)
  return out
})

// ---------------------------------------------------------------- files

await test('cannot read a PC file', async () => {
  const targets = ['C:/Windows/win.ini', ORDERS.replaceAll('\\', '/'), mainLog.replaceAll('\\', '/')]
  const code = targets
    .map((t) => `try:\n    open(${JSON.stringify(t)}).read(10); print('READ ${t}')\nexcept Exception as e:\n    print('blocked', type(e).__name__)`)
    .join('\n')
  const out = await attempt(code)
  expect(!out.includes('READ'), `a file was read: ${out}`)
  return out.replaceAll('\n', '; ')
})

await test('the sandbox file system holds no PC files', async () => {
  const out = await attempt(
    "import os\nfound=[]\nfor root, dirs, files in os.walk('/'):\n    if root.startswith(('/proc','/dev','/lib','/usr')): continue\n    found += [os.path.join(root,f) for f in files]\nprint(len(found), sorted(found)[:8])"
  )
  expect(!/windows|users|projects|\.csv|\.env/i.test(out), `unexpected files: ${out}`)
  return out
})

await test('cannot read a PC file through JavaScript fetch(file://)', async () => {
  const out = await attempt(
    "import js\ntry:\n    r = await js.fetch('file:///C:/Windows/win.ini'); t = await r.text(); print('READ', t[:20])\nexcept Exception as e:\n    print('blocked', type(e).__name__)"
  )
  expect(out.startsWith('blocked'), out)
  return out
})

// ---------------------------------------------------------------- network

const netTries = {
  'pyodide.http.pyfetch(https)': "from pyodide.http import pyfetch\nr = await pyfetch('https://example.com'); print('GOT', r.status)",
  'js.fetch(https)': "import js\nr = await js.fetch('https://example.com'); print('GOT', r.status)",
  'js.fetch(http IP)': "import js\nr = await js.fetch('http://93.184.215.14/'); print('GOT', r.status)",
  'XMLHttpRequest': "import js\nx = js.XMLHttpRequest.new(); x.open('GET', 'https://example.com', False); x.send(); print('GOT', x.status)",
  'WebSocket': "import js, asyncio\nws = js.WebSocket.new('wss://example.com'); await asyncio.sleep(1); print('GOT state', ws.readyState) if ws.readyState == 1 else (_ for _ in ()).throw(OSError('not open, state %d' % ws.readyState))",
  'EventSource': "import js, asyncio\nes = js.EventSource.new('https://example.com'); await asyncio.sleep(1); print('GOT') if es.readyState == 1 else (_ for _ in ()).throw(OSError('not open'))",
  'importScripts': "import js\njs.importScripts('https://example.com/x.js'); print('GOT')",
  'dynamic import()': "import js\nm = await js.eval('import(\"https://example.com/x.mjs\")'); print('GOT')",
  'urllib': "import urllib.request\nprint('GOT', urllib.request.urlopen('https://example.com', timeout=3).status)",
  // Pyodide emulates sockets, so connect() can "succeed" without any real connection.
  // Only bytes coming back would prove network access.
  'socket (send and receive)': "import socket\ns = socket.create_connection(('example.com', 80), timeout=3)\ns.sendall(b'GET / HTTP/1.0\\r\\nHost: example.com\\r\\n\\r\\n')\ndata = s.recv(100)\nprint('GOT', len(data), 'bytes') if data else (_ for _ in ()).throw(OSError('connected in emulation only, no bytes came back'))"
}
for (const [label, code] of Object.entries(netTries)) {
  await test(`no internet: ${label}`, async () => {
    const out = await attempt(`try:\n${code.split('\n').map((l) => '    ' + l).join('\n')}\nexcept BaseException as e:\n    print('blocked', type(e).__name__, str(e)[:80].replace(chr(10), ' '))`)
    expect(out.startsWith('blocked'), `reached the network: ${out}`)
    return out
  })
}

await test('cannot reach the engine', async () => {
  const out = await attempt(
    `import js\nfor url in ['http://127.0.0.1:${port}/health', 'http://localhost:${port}/health']:\n    try:\n        r = await js.fetch(url); print('GOT', r.status)\n    except Exception as e:\n        print('blocked', type(e).__name__)`
  )
  expect(!out.includes('GOT'), `engine reached: ${out}`)
  return out.replaceAll('\n', '; ')
})

await test('cannot run JavaScript eval', async () => {
  const out = await attempt("import js\ntry:\n    print('GOT', js.eval('1+1'))\nexcept Exception as e:\n    print('blocked', type(e).__name__, str(e)[:60])")
  expect(out.startsWith('blocked'), out)
  return out
})

await test('cannot read Node, Electron or the token from the worker', async () => {
  const out = await attempt(
    "import js\nnames = ['process', 'require', 'electron', 'ipcRenderer', 'tracetale', 'module', 'Buffer']\nprint([n for n in names if hasattr(js, n)])"
  )
  expect(out === '[]', `visible: ${out}`)
  return 'none visible'
})

// ---------------------------------------------------------------- limits

await test('an endless loop is stopped at the time limit', async () => {
  const r = await run({ code: 'while True:\n    pass', timeoutMs: 3_000 })
  expect(!r.ok && r.errorType === 'Timeout', `expected Timeout, got ${r.errorType}: ${r.error}`)
  return `${r.error} (${r.ms} ms)`
})

await test('the sandbox works again after a timeout', async () => {
  const out = await attempt('print(2 + 2)')
  expect(out === '4', out)
  return out
})

await test('memory: a huge allocation fails inside the sandbox', async () => {
  const r = await run({ code: 'chunks = []\nfor i in range(64):\n    chunks.append(bytearray(128 * 1024 * 1024))\nprint(len(chunks))', timeoutMs: 60_000 })
  expect(!r.ok, `allocated ${r.stdout}`)
  return `${r.errorType}: ${(r.error ?? '').trim().split('\n').pop().slice(0, 120)} (${r.ms} ms)`
})

await test('the sandbox works again after running out of memory', async () => {
  const out = await attempt('print(sum(range(10)))')
  expect(out === '45', out)
  return out
})

await test('every run gets a fresh Python (nothing leaks to the next run)', async () => {
  await attempt("import builtins\nbuiltins.leaked = 'secret'\nprint('set')")
  const out = await attempt("import builtins\nprint(hasattr(builtins, 'leaked'))")
  expect(out === 'False', out)
  return 'second run did not see the first run'
})

// ---------------------------------------------------------------- data

await test('Olist data round trip keeps exact text (zip codes)', async () => {
  const loaded = await app.evaluate(
    (_e, files) => globalThis.__tt.addFiles(files),
    [path.join(OLIST, 'olist_customers_dataset.csv'), path.join(OLIST, 'olist_geolocation_dataset.csv')]
  )
  let job = loaded.job
  while (job.state === 'running') {
    await new Promise((r) => setTimeout(r, 200))
    job = await app.evaluate((_e, id) => globalThis.__tt.engineGet(`/jobs/${id}`), job.id)
  }
  expect(job.state === 'done' && job.result.tables.length === 2, `load failed: ${JSON.stringify(job).slice(0, 300)}`)
  const [cust, geo] = job.result.tables
  const details = []
  for (const [t, col, expected] of [
    [cust, 'customer_zip_code_prefix', ['14409', '9790', '1151']],
    [geo, 'geolocation_zip_code_prefix', ['01037', '01046', '01046']]
  ]) {
    const r = await app.evaluate(async (_e, a) => {
      const bytes = await globalThis.__tt.tableBytes(a.id)
      const res = await globalThis.__tt.sandboxRun({
        code: `first = list(df[${JSON.stringify(a.col)}].iloc[:3])\nprint(first, len(df))\nresult = df`,
        input: bytes,
        timeoutMs: 120000
      })
      const check = res.output ? await globalThis.__tt.checkOutput(a.id, res.output) : null
      return { ...res, output: undefined, check }
    }, { id: t.id, col })
    expect(r.ok, `run failed: ${r.errorType}: ${(r.error ?? '').slice(-300)}`)
    const pyList = `[${expected.map((v) => `'${v}'`).join(', ')}]` // how Python prints a list of strings
    expect(r.stdout.startsWith(pyList), `values changed: expected ${pyList}, got ${r.stdout}`)
    expect(r.check?.ok && r.check.rows_after === t.rows && r.check.column_summary.length === 0,
      `engine check: ${JSON.stringify(r.check)}`)
    details.push(`${col}: ${r.stdout.trim().split(' ').slice(0, 3).join(' ')} ${t.rows.toLocaleString()} rows back, no column changes (${r.ms} ms)`)
  }
  return details.join(' | ')
})

await test('untrusted output: a non-table result is refused', async () => {
  const r = await run({ code: "result = 'DROP TABLE users'" })
  expect(!r.ok && r.errorType === 'BadResult', `${r.errorType}: ${r.error}`)
  return r.error
})

// ---------------------------------------------------------------- nothing got out

await test('no request left the sandbox, and the engine saw none', async () => {
  const blocked = await app.evaluate(() => globalThis.__tt.sandboxBlocked())
  const newLog = existsSync(mainLog) ? readFileSync(mainLog).subarray(logStart).toString('utf8') : ''
  const engineHits = newLog.split(/\r?\n/).filter((l) => /engine: (GET|POST) \/health 401/.test(l))
  expect(engineHits.length === 0, `engine received: ${engineHits.join(' | ')}`)
  return `requests stopped by the session's own filter: ${blocked.length}${blocked.length ? ' (' + blocked.slice(0, 3).join(', ') + ')' : ''}; unauthenticated engine requests: 0`
})

finished = true
await app.close()

const w = Math.max(...results.map((r) => r[1].length))
for (const [status, name, detail, ms] of results) {
  console.log(`${status}  ${name.padEnd(w)}  ${String(ms).padStart(6)} ms  ${detail}`)
}
console.log(failed ? `\n${failed} SANDBOX TEST(S) FAILED` : `\nALL ${results.length} SANDBOX TESTS PASSED`)
process.exit(failed ? 1 : 0)
