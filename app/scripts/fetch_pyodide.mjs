// Prepare the offline Pyodide files for the sandbox (run once at build time).
//
//   node scripts/fetch_pyodide.mjs
//
// Copies the Pyodide runtime from node_modules/pyodide and downloads the
// Python packages the sandbox needs (pandas, pyarrow and their dependencies)
// from the Pyodide CDN for the SAME version. Every download is checked against
// the SHA-256 in pyodide-lock.json; a mismatch stops the script.
// At run time the sandbox never downloads anything.

import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const src = path.join(appDir, 'node_modules', 'pyodide')
const out = path.join(appDir, 'sandbox', 'pyodide')
const version = JSON.parse(readFileSync(path.join(src, 'package.json'), 'utf8')).version
const cdn = `https://cdn.jsdelivr.net/pyodide/v${version}/full/`
const WANTED = ['pandas', 'pyarrow']
const RUNTIME = ['pyodide.mjs', 'pyodide.asm.mjs', 'pyodide.asm.wasm', 'python_stdlib.zip', 'pyodide-lock.json']

const sha256 = (buf) => createHash('sha256').update(buf).digest('hex')

mkdirSync(out, { recursive: true })
for (const f of RUNTIME) copyFileSync(path.join(src, f), path.join(out, f))
console.log(`Pyodide ${version} runtime copied (${RUNTIME.length} files)`)

const lock = JSON.parse(readFileSync(path.join(src, 'pyodide-lock.json'), 'utf8'))
const needed = new Set()
const visit = (name) => {
  const key = name.toLowerCase()
  if (needed.has(key)) return
  const pkg = lock.packages[key]
  if (!pkg) throw new Error(`package ${name} is not in pyodide-lock.json`)
  needed.add(key)
  for (const dep of pkg.depends ?? []) visit(dep)
}
WANTED.forEach(visit)

let failed = false
for (const name of needed) {
  const { file_name: file, sha256: expected } = lock.packages[name]
  const dest = path.join(out, file)
  if (existsSync(dest) && sha256(readFileSync(dest)) === expected) {
    console.log(`  skipped ${file} (already verified)`)
    continue
  }
  const res = await fetch(cdn + file)
  if (!res.ok) {
    console.log(`  FAILED ${file}: HTTP ${res.status} ${res.statusText}`)
    failed = true
    continue
  }
  const buf = Buffer.from(await res.arrayBuffer())
  const actual = sha256(buf)
  if (actual !== expected) {
    console.log(`  FAILED ${file}: SHA-256 ${actual} does not match pyodide-lock.json ${expected}`)
    failed = true
    continue
  }
  writeFileSync(dest + '.part', buf)
  renameSync(dest + '.part', dest)
  console.log(`  downloaded ${file} (${(buf.length / 1024 ** 2).toFixed(1)} MB, SHA-256 verified)`)
}

if (failed) {
  console.log('Some packages failed; the sandbox will not work offline until this script succeeds.')
  process.exit(1)
}
writeFileSync(path.join(out, 'packages.json'), JSON.stringify([...needed].sort(), null, 2))
console.log(`Ready: ${needed.size} packages in ${out}`)
