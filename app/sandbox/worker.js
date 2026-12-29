// Sandbox worker: one Pyodide instance, used for exactly one run, then terminated.
// Input table arrives as Arrow bytes and becomes `df` (pandas). If the code sets
// `result` to a DataFrame, it goes back as Arrow bytes. Values stay text exactly
// as stored, so "01037" stays "01037".

import { loadPyodide } from './pyodide/pyodide.mjs'

const MAX_STDOUT = 20_000
let out = ''
const capture = (s) => {
  if (out.length < MAX_STDOUT) out += s + '\n'
}

const pyodideReady = (async () => {
  const py = await loadPyodide({
    indexURL: new URL('./pyodide/', import.meta.url).href,
    packages: ['pandas', 'pyarrow'],
    stdout: capture,
    stderr: capture
  })
  out = '' // drop package-loading messages
  return py
})()

pyodideReady.then(
  () => self.postMessage({ type: 'ready' }),
  (err) => self.postMessage({ type: 'startup-error', error: String(err?.message ?? err) })
)

const LOAD_INPUT = `
import pyarrow as _pa
with open('/tmp/in.arrow', 'rb') as _f:
    df = _pa.ipc.open_stream(_f.read()).read_all().to_pandas()
import os as _os
_os.remove('/tmp/in.arrow')
del _pa, _f, _os
`

const SAVE_RESULT = `
import pandas as _pd, pyarrow as _pa
_r = globals().get('result')
_kind = 'none'
if isinstance(_r, _pd.DataFrame):
    _t = _pa.Table.from_pandas(_r, preserve_index=False)
    with _pa.OSFile('/tmp/out.arrow', 'wb') as _sink:
        with _pa.ipc.new_stream(_sink, _t.schema) as _w:
            _w.write_table(_t)
    _kind = 'table'
elif _r is not None:
    _kind = 'other:' + type(_r).__name__
_kind
`

self.onmessage = async (e) => {
  const { id, code, input } = e.data ?? {}
  const py = await pyodideReady
  const g = py.globals.get('dict')()
  try {
    if (input) {
      py.FS.writeFile('/tmp/in.arrow', new Uint8Array(input))
      await py.runPythonAsync(LOAD_INPUT, { globals: g })
    }
    await py.runPythonAsync(code, { globals: g, filename: '<script>' })
    const kind = await py.runPythonAsync(SAVE_RESULT, { globals: g })
    let output = null
    if (kind === 'table') {
      output = py.FS.readFile('/tmp/out.arrow').buffer
      py.FS.unlink('/tmp/out.arrow')
    } else if (kind !== 'none') {
      self.postMessage({ type: 'done', id, result: { ok: false, errorType: 'BadResult', error: `result must be a pandas DataFrame, not ${kind.slice(6)}.`, stdout: out } })
      return
    }
    self.postMessage({ type: 'done', id, result: { ok: true, stdout: out, output } }, output ? [output] : [])
  } catch (err) {
    const msg = String(err?.message ?? err)
    // Pyodide puts the Python traceback in the message; the last line names the error.
    const last = msg.trim().split('\n').pop() ?? msg
    const errorType = /^(\w+(Error|Exception|Interrupt))\b/.exec(last)?.[1] ?? err?.type ?? 'Error'
    self.postMessage({ type: 'done', id, result: { ok: false, errorType, error: msg.slice(-4000), stdout: out } })
  } finally {
    g.destroy()
  }
}
