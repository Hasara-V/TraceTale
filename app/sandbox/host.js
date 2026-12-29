// Sandbox host page. Runs each job in a FRESH Pyodide worker and enforces the time limit.
// A spare worker is warmed up in the background so the next run starts quickly.

const WORKER_URL = new URL('./worker.js', import.meta.url)
let port = null
let spare = null // { worker, ready: Promise }
const queue = []
let busy = false

function log(text) {
  port?.postMessage({ type: 'log', text })
}

function newWorker() {
  const worker = new Worker(WORKER_URL, { type: 'module', name: 'pyodide' })
  const ready = new Promise((resolve, reject) => {
    const onMsg = (e) => {
      if (e.data?.type === 'ready') {
        worker.removeEventListener('message', onMsg)
        resolve()
      } else if (e.data?.type === 'startup-error') {
        worker.removeEventListener('message', onMsg)
        reject(new Error(e.data.error))
      }
    }
    worker.addEventListener('message', onMsg)
    worker.addEventListener('error', (e) => reject(new Error(e.message || 'worker failed to start')), { once: true })
  })
  ready.catch(() => {})
  return { worker, ready }
}

function takeWorker() {
  const w = spare ?? newWorker()
  spare = newWorker() // warm the next one now
  return w
}

async function runJob(job) {
  const started = performance.now()
  const { worker, ready } = takeWorker()
  try {
    await ready
  } catch (err) {
    worker.terminate()
    return { ok: false, errorType: 'SandboxStartFailed', error: `Python could not start: ${err.message}` }
  }
  return new Promise((resolve) => {
    let settled = false
    const finish = (result) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      worker.terminate() // never reused: the next run gets a clean Python
      resolve({ ...result, ms: Math.round(performance.now() - started) })
    }
    const timer = setTimeout(
      () => finish({ ok: false, errorType: 'Timeout', error: `Stopped after the ${job.timeoutMs / 1000} s time limit.` }),
      job.timeoutMs
    )
    worker.addEventListener('message', (e) => {
      if (e.data?.type === 'done' && e.data.id === job.id) finish(e.data.result)
    })
    worker.addEventListener('error', (e) =>
      finish({ ok: false, errorType: 'WorkerCrashed', error: `The sandbox worker crashed: ${e.message || 'unknown error'}` })
    )
    const transfer = job.input ? [job.input] : []
    worker.postMessage({ type: 'run', id: job.id, code: job.code, input: job.input }, transfer)
  })
}

async function pump() {
  if (busy) return
  busy = true
  while (queue.length) {
    const job = queue.shift()
    const result = await runJob(job)
    // Copied, not transferred: a port to the main process can only transfer other ports.
    try {
      port.postMessage({ type: 'result', id: job.id, result })
    } catch (err) {
      port.postMessage({ type: 'result', id: job.id, result: { ok: false, errorType: 'SendFailed', error: `Could not return the result: ${err.message}` } })
    }
  }
  busy = false
}

window.addEventListener('message', (e) => {
  if (e.data !== 'tt-sandbox-port' || port || !e.ports?.[0]) return
  port = e.ports[0]
  port.onmessage = (msg) => {
    const m = msg.data
    if (m?.type !== 'run' || typeof m.id !== 'number' || typeof m.code !== 'string') return
    const input = m.input instanceof ArrayBuffer ? m.input : m.input?.buffer instanceof ArrayBuffer ? m.input.buffer : null
    log(`job ${m.id}: input ${m.input === null ? 'none' : Object.prototype.toString.call(m.input)} -> ${input ? input.byteLength + ' bytes' : 'none'}`)
    queue.push({ id: m.id, code: m.code, input, timeoutMs: Number(m.timeoutMs) || 20000 })
    void pump()
  }
  spare = newWorker()
  log('sandbox host ready')
})
