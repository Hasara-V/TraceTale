// Window check with the real app: add all Olist files through the "Add files" button,
// wait for previews, profiles and joins, and check the window never freezes.
//
//   node scripts/ui_check.mjs [--exe <path>] [--shots <folder>]
//
// The Windows file dialog cannot be driven by a test, so this replaces
// dialog.showOpenDialog in the main process with one that returns the Olist files.

import { readdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { _electron as electron } from 'playwright-core'

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repo = path.resolve(appDir, '..')
const argv = process.argv.slice(2)
const exe = argv.includes('--exe') ? argv[argv.indexOf('--exe') + 1] : null
const shots = argv.includes('--shots') ? argv[argv.indexOf('--shots') + 1] : null
const olist = path.join(repo, 'data', 'olist')
const files = readdirSync(olist).filter((f) => f.endsWith('.csv')).map((f) => path.join(olist, f))
const rejected = [path.join(repo, '.env'), path.join(repo, 'local', 'plan.pdf')] // must be refused, never read

let failed = false
const fail = (m) => {
  failed = true
  console.log(`FAIL: ${m}`)
}
const ok = (m) => console.log(`ok: ${m}`)

const app = exe ? await electron.launch({ executablePath: exe }) : await electron.launch({ args: ['.'], cwd: appDir })
const page = await app.firstWindow()
page.on('pageerror', (e) => fail(`page error: ${e.message}`))
await page.setViewportSize({ width: 1440, height: 900 }).catch(() => undefined)
await page.getByText('Engine connected').waitFor({ timeout: 60_000 })

await app.evaluate(({ dialog }, paths) => {
  dialog.showOpenDialog = async () => ({ canceled: false, filePaths: paths })
}, [...files, ...rejected])

// Responsiveness: a timer in the page records the longest gap between ticks while work runs.
await page.evaluate(() => {
  window.__gap = 0
  let last = performance.now()
  window.__tick = setInterval(() => {
    const now = performance.now()
    window.__gap = Math.max(window.__gap, now - last - 50)
    last = now
  }, 50)
})

const t0 = Date.now()
await page.getByRole('button', { name: 'Add files…' }).click()
await page.locator('.file-item').nth(files.length - 1).waitFor({ timeout: 120_000 })
ok(`${files.length} tables listed after ${Date.now() - t0} ms`)

for (const name of ['.env', 'plan.pdf']) {
  if (await page.getByText(`${name}: not a CSV, Excel, Parquet or SQLite file.`).isVisible()) ok(`${name} refused with a message`)
  else fail(`${name} was not refused`)
}

// Profiles run one table after another, so the job list can be empty for a moment
// between two jobs. Wait until it has stayed empty for 2 seconds.
await page.waitForFunction(
  () => {
    if (document.querySelector('.jobs')) window.__lastBusy = performance.now()
    return performance.now() - (window.__lastBusy ?? 0) > 2000
  },
  null,
  { timeout: 300_000, polling: 100 }
)
ok(`all loads, profiles and joins finished after ${((Date.now() - t0) / 1000).toFixed(1)} s`)
const gap = await page.evaluate(() => {
  clearInterval(window.__tick)
  return Math.round(window.__gap)
})
if (gap > 200) fail(`window froze for ${gap} ms`)
else ok(`longest window freeze while working: ${gap} ms`)

const rowCount = async (label) => (await page.locator('.file-item', { hasText: label }).locator('.file-meta').innerText()).trim()
ok(`orders: ${await rowCount('olist_orders_dataset.csv')}, items: ${await rowCount('olist_order_items_dataset.csv')}`)

// Leading zeros in the preview (geolocation stores "01037").
await page.locator('.file-item', { hasText: 'olist_geolocation_dataset.csv' }).click()
await page.locator('.preview tbody tr').first().waitFor()
const firstZip = await page.locator('.preview tbody tr').first().locator('td').nth(1).innerText()
if (firstZip.trim() === '01037') ok('geolocation preview shows "01037"')
else fail(`geolocation preview shows "${firstZip}"`)
if (shots) await page.screenshot({ path: path.join(shots, '1-overview-geolocation.png') })

await page.locator('.file-item', { hasText: 'olist_orders_dataset.csv' }).click()
await page.getByRole('tab', { name: 'Profile' }).click()
await page.locator('table.issues tbody tr').first().waitFor()
const missingRow = page.locator('table.issues tbody tr', { hasText: 'order_delivered_customer_date' }).first()
ok(`orders profile: ${(await missingRow.innerText()).replace(/\s+/g, ' ').slice(0, 90)}`)
if (shots) await page.screenshot({ path: path.join(shots, '2-profile-orders.png') })

await page.getByRole('tab', { name: 'Joins' }).click()
await page.locator('.view table tbody tr').first().waitFor({ timeout: 60_000 })
const joinRows = await page.locator('.view table tbody tr').count()
const zipNote = await page.getByText('leading zeros are ignored').first().isVisible()
ok(`${joinRows} join suggestions; leading-zero note shown: ${zipNote}`)
if (!zipNote) fail('zip join note missing')
if (shots) await page.screenshot({ path: path.join(shots, '3-joins.png') })

const closed = app.waitForEvent('close')
await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find((w) => w.isVisible())?.close())
await closed
console.log(failed ? 'UI CHECK FAILED' : 'UI CHECK PASSED')
process.exit(failed ? 1 : 0)
