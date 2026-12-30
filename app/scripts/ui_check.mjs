// Window check with the real app: add all Olist files through the "Add files" button,
// wait for previews, profiles and joins, and check the window never freezes.
// Then the Cleaner on a small file with known problems: two groups, default ticks,
// approve -> before/after -> save a new file -> undo. The original file must not change.
//
//   node scripts/ui_check.mjs [--exe <path>] [--shots <folder>]
//
// The Windows file dialog cannot be driven by a test, so this replaces
// dialog.showOpenDialog in the main process with one that returns the Olist files.

import { createHash } from 'node:crypto'
import { existsSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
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

// A small file with one problem of each kind the Cleaner can fix, plus repeat IDs (worth checking).
const work = mkdtempSync(path.join(tmpdir(), 'tt-ui-'))
const messy = path.join(work, 'messy_shop.csv')
const lines = ['id,zip,state,city,qty']
const states = ['IL', 'IN', 'OH', 'MI', 'WI']
for (let i = 1; i <= 100; i++) lines.push(`${i},0${12300 + (i % 20)},${states[(i % 20) % 5]},Springfield,${1 + (i % 5)}`)
lines[4] = '4,012304,WI,Springfield,lots' // wrong type
lines[6] = '6,012306,IN,springfield,2' // spelling variant: the proposed change must be shown before approval
lines.push(lines[20]) // identical to row 20
lines.push('5,012305,IN,Springfield,3') // same ID, different values
writeFileSync(messy, lines.join('\n') + '\n')
const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

// Run SQL in the Ask tab's "Advanced: Run SQL" box and return what the Results panel shows.
async function runSql(sql) {
  await page.getByRole('tab', { name: 'Ask' }).click()
  const n = await page.locator('.history-item').count()
  await page.getByLabel('SQL query').fill(sql)
  await page.getByRole('button', { name: 'Run query' }).click()
  // Done when a new result is listed, or an error box appears (it is cleared when a query starts).
  await page.waitForFunction(
    (n) => document.querySelectorAll('.history-item').length > n || document.querySelector('[data-testid=query-error]'),
    n, { timeout: 60_000 })
  const error = await page.getByTestId('query-error').count()
  if (error) return { error: (await page.getByTestId('query-error').innerText()).replace(/\s+/g, ' ') }
  const table = page.locator('.panel.results')
  return {
    label: await table.getByTestId('data-label').first().innerText(),
    note: await table.getByTestId('row-note').first().innerText(),
    first: (await table.locator('tbody tr').first().innerText()).replace(/\s+/g, ' ').trim(),
    warning: (await table.locator('.join-warning').count()) ? await table.locator('.join-warning').first().innerText() : ''
  }
}

// Layout at about 1580 px and at the smallest window the app allows (900 x 560): nothing may need
// sideways scrolling, the approve bar must not cover the last finding, and side panels must stay on screen.
async function layout(label) {
  for (const [w, h] of [[1580, 900], [900, 560]]) {
    await page.setViewportSize({ width: w, height: h }).catch(() => undefined)
    await page.waitForTimeout(400)
    const r = await page.evaluate(() => {
      const v = document.querySelector('main .view')
      const vr = v.getBoundingClientRect()
      v.scrollTop = v.scrollHeight
      const rows = v.querySelectorAll('tr.finding-detail, .join-card')
      const last = rows.length ? rows[rows.length - 1].getBoundingClientRect() : null
      const bar = document.querySelector('.approve-bar')?.getBoundingClientRect()
      const results = document.querySelector('.panel.results').getBoundingClientRect()
      return {
        sideways: v.scrollWidth - v.clientWidth,
        lastHidden: last ? last.bottom > vr.bottom + 1 || (bar ? last.bottom > bar.top + 1 : false) : false,
        offScreen: Math.round(results.right - window.innerWidth),
        centre: Math.round(vr.width)
      }
    })
    const what = `${label} at ${w}px`
    if (r.sideways > 1) fail(`${what}: needs ${r.sideways}px of sideways scrolling`)
    else if (r.lastHidden) fail(`${what}: the last item is hidden`)
    else if (r.offScreen > 1) fail(`${what}: the Results panel is ${r.offScreen}px off screen`)
    else ok(`${what}: no sideways scrolling, last item visible, work area ${r.centre}px`)
    if (shots) await page.screenshot({ path: path.join(shots, `L-${label}-${w}.png`) })
  }
  await page.setViewportSize({ width: 1440, height: 900 }).catch(() => undefined)
  await page.waitForTimeout(200)
}
const messySha = sha(messy)

let failed = false
const fail = (m) => {
  failed = true
  console.log(`FAIL: ${m}`)
}
const ok = (m) => console.log(`ok: ${m}`)

const app = exe ? await electron.launch({ executablePath: exe }) : await electron.launch({ args: ['.'], cwd: appDir })
const page = await app.firstWindow()
page.on('pageerror', (e) => fail(`page error: ${e.message}`))
// The strict window CSP must hold with charts: any violation fails the check.
page.on('console', (m) => {
  if (/Content Security Policy|Refused to/i.test(m.text())) fail(`CSP violation: ${m.text().slice(0, 200)}`)
})
await page.setViewportSize({ width: 1440, height: 900 }).catch(() => undefined)
await page.getByText('Engine connected').waitFor({ timeout: 60_000 })

await app.evaluate(({ dialog }, paths) => {
  dialog.showOpenDialog = async () => ({ canceled: false, filePaths: paths })
}, [...files, messy, ...rejected])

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
await page.locator('.file-item').nth(files.length).waitFor({ timeout: 120_000 })
ok(`${files.length + 1} tables listed after ${Date.now() - t0} ms`)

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

// Groups: the missing delivery date is "Worth checking" and starts unticked (it has no automatic fix at all).
const worth = page.locator('section[aria-label="Worth checking"]')
if (await worth.locator('tr', { hasText: 'order_delivered_customer_date' }).count()) ok('missing delivery date is under Worth checking')
else fail('missing delivery date is not under Worth checking')

// e. Sticky header: after scrolling, nothing may show above the header row.
await page.setViewportSize({ width: 1440, height: 560 }).catch(() => undefined)
const headerGap = await page.evaluate(() => {
  const view = document.querySelector('.profile-view')
  const table = view.querySelector('table.issues')
  view.scrollTop = table.offsetTop + 120
  const v = view.getBoundingClientRect()
  const hits = []
  for (const dy of [0.5, 2, 6, 12]) {
    const el = document.elementFromPoint(v.left + 60, v.top + dy)
    hits.push(el?.closest('th') ? 'th' : el?.closest('td') ? 'td' : el?.tagName ?? 'none')
  }
  return { scrolled: view.scrollTop, hits }
})
if (headerGap.scrolled > 0 && headerGap.hits.every((h) => h === "th")) ok(`sticky header has no gap above it (scrolled ${headerGap.scrolled}px)`)
else fail(`rows show above the sticky header: ${JSON.stringify(headerGap)}`)
if (shots) await page.screenshot({ path: path.join(shots, '2b-profile-scrolled.png') })
await page.setViewportSize({ width: 1440, height: 900 }).catch(() => undefined)
await layout('profile-orders')
await page.locator('.file-item', { hasText: 'olist_order_reviews_dataset.csv' }).click()
await page.locator('section[aria-label="Worth checking"]').waitFor({ timeout: 60_000 })
await layout('profile-reviews') // long free-text example values must wrap

// Cleaner on the small file.
await page.locator('.file-item', { hasText: 'messy_shop.csv' }).click()
await page.locator('section[aria-label="Likely errors"]').waitFor({ timeout: 60_000 })
const box = (id) => page.locator(`tr[data-finding="${id}"] input[type=checkbox]`)
const checked = async (id) => ((await box(id).count()) ? await box(id).isChecked() : null)
const likelyOn = (await checked('inconsistent_spelling:city')) === true && (await checked('duplicate_rows:')) === true
const worthOff = (await checked('dependency:state')) !== true && (await page.locator('tr[data-finding="duplicate_key:id"] input').count()) === 0
if (likelyOn) ok('"Likely error" fixes start ticked')
else fail('"Likely error" fixes are not ticked by default')
if ((await checked('wrong_type:qty')) === false) ok('"Wrong type" starts unticked (its fix removes the value)')
else fail('"Wrong type" should start unticked')
const removes = await page.locator('tr[data-detail="wrong_type:qty"] .fix-text').innerText()
if (removes.includes('This removes the value.')) ok(`wrong type says: "${removes}"`)
else fail(`wrong type fix text: "${removes}"`)
const proposed = (await page.locator('tr[data-detail="inconsistent_spelling:city"] .proposed').innerText()).replace(/\s+/g, ' ')
if (proposed.includes('springfield → Springfield')) ok(`proposed change shown before approval: ${proposed}`)
else fail(`proposed change not shown: "${proposed}"`)
await box('wrong_type:qty').check()
if (worthOff) ok('"Worth checking" boxes start unticked; repeated IDs have no automatic fix')
else fail('a "Worth checking" finding starts ticked')
const before = await page.locator('.preview tbody tr').nth(3).innerText()
await page.getByRole('button', { name: 'Approve and run on the full table' }).click()
await page.locator('.clean-review').waitFor({ timeout: 60_000 })
const review = (await page.locator('.before-after').innerText()).replace(/\s+/g, ' ')
ok(`before/after: ${review}`)
if (!/Rows 102 101/.test(review)) fail('before/after rows are not 102 -> 101')
if ((await page.locator('.preview tbody tr').nth(3).innerText()) !== before) fail('the table changed before Save')
if (shots) await page.screenshot({ path: path.join(shots, '4-cleaner-review.png') })
await layout('cleaner-review')

const out = path.join(work, 'messy_shop_cleaned.csv')
await app.evaluate(({ dialog }, file) => {
  dialog.showSaveDialog = async () => ({ canceled: false, filePath: file })
}, out)
await page.getByRole('button', { name: 'Save cleaned copy…' }).click()
await page.getByText('Cleaned: using the cleaned table.').waitFor({ timeout: 60_000 })
await page.locator('.file-item', { hasText: 'messy_shop.csv' }).locator('.cleaned-badge').waitFor({ timeout: 10_000 })
ok('file list says "Cleaned"')
await page.locator('.panel.results .cleaned-badge').waitFor({ timeout: 30_000 })
ok(`Results panel says: "${(await page.locator('.panel.results .preview-wrap p').first().innerText()).trim()}"`)
const savedRows = readFileSync(out, 'utf8').trim().split('\n')
if (existsSync(out) && savedRows.length === 102 && savedRows[0] === 'id,zip,state,city,qty') ok('cleaned copy saved as a new file, without the hidden row number')
else fail(`saved file looks wrong: ${savedRows.length} lines, header ${savedRows[0]}`)
if (existsSync(path.join(work, 'messy_shop_cleaned.cleaning.py'))) ok('cleaning script saved next to it')
else fail('cleaning script missing')
if (sha(messy) === messySha) ok('original file unchanged (same SHA-256)')
else fail('ORIGINAL FILE CHANGED')
if (shots) await page.screenshot({ path: path.join(shots, '5-cleaner-saved.png') })
const cleanedQ = await runSql('SELECT count(*) AS n FROM messy_shop')
if (cleanedQ.label === 'Cleaned data' && cleanedQ.first.endsWith('101')) ok(`query on the saved table: ${cleanedQ.label}, ${cleanedQ.first}`)
else fail(`query on the saved table: ${JSON.stringify(cleanedQ)}`)
await page.locator('.file-item', { hasText: 'messy_shop.csv' }).click()
await page.getByRole('tab', { name: 'Profile' }).click()
await page.getByText('Cleaned: using the cleaned table.').waitFor({ timeout: 60_000 })
await layout('cleaner-saved')
await page.getByRole('button', { name: 'Undo cleaning' }).click()
await page.locator('.file-item', { hasText: 'messy_shop.csv' }).getByText('102 rows').waitFor({ timeout: 60_000 })
ok('undo brings back all 102 rows')
const afterUndo = await runSql('SELECT count(*) AS n FROM messy_shop')
if (afterUndo.label === 'Original data' && afterUndo.first.endsWith('102')) ok(`after undo: ${afterUndo.label}, ${afterUndo.first}`)
else fail(`after undo: ${JSON.stringify(afterUndo)}`)

await page.getByRole('tab', { name: 'Joins' }).click()
await page.locator('.join-card').first().waitFor({ timeout: 60_000 })
const joinRows = await page.locator('.join-card').count()
const zipNote = await page.getByText('would match if leading zeros were ignored').first().isVisible()
const warnings = await page.locator('.join-warning').count()
ok(`${joinRows} join suggestions; leading-zero note shown: ${zipNote}; many-to-many warnings: ${warnings}`)
if (!zipNote) fail('zip join note missing')
if (!warnings) fail('no many-to-many warning shown (Olist zip codes repeat on both sides)')
if (shots) await page.screenshot({ path: path.join(shots, '3-joins.png') })
await layout('joins')

// 4A/4B: the read-only SQL box and the result tabs.
const normal = await runSql('SELECT order_status, count(*) AS orders FROM olist_orders_dataset GROUP BY 1 ORDER BY 2 DESC')
if (normal.label === 'Original data' && normal.note === 'All 8 rows of the result.' && normal.first === '1 delivered 96,478') ok(`normal query: ${normal.label}; ${normal.note}; first row "${normal.first}"`)
else fail(`normal query: ${JSON.stringify(normal)}`)
if (shots) await page.screenshot({ path: path.join(shots, '6-query-table.png') })
await page.locator('.panel.results').getByRole('tab', { name: 'Chart' }).click()
await page.getByTestId('chart').locator('canvas').first().waitFor({ timeout: 10_000 })
ok('chart drawn (canvas), with no CSP violation so far')
if (shots) await page.screenshot({ path: path.join(shots, '7-query-chart.png') })
await layout('ask-chart')
await page.locator('.panel.results').getByRole('tab', { name: 'SQL' }).click()
const sqlView = await page.locator('.sql-view').innerText()
if (sqlView.includes('data.olist_orders_dataset') && sqlView.includes('original data')) ok('SQL tab shows the checked SQL and the table version')
else fail('SQL tab is missing the checked SQL or the table version')
const blocked = await runSql("SELECT * FROM read_csv('C:/Windows/win.ini')")
if (blocked.error?.startsWith('Blocked:')) ok(`blocked query: ${blocked.error}`)
else fail(`read_csv was not blocked: ${JSON.stringify(blocked)}`)
const dropped = await runSql('DROP TABLE olist_orders_dataset')
if (dropped.error?.startsWith('Blocked:')) ok(`blocked query: ${dropped.error}`)
else fail(`DROP was not blocked: ${JSON.stringify(dropped)}`)
const cut = await runSql('SELECT * FROM olist_orders_dataset')
if (cut.note === 'Cut at the row limit: showing the first 1,000 of 99,441 rows. This is not the full result.') ok(`cut result: ${cut.note}`)
else fail(`cut result note: ${JSON.stringify(cut)}`)
const m2m = await runSql('SELECT count(*) AS joined_rows, sum(p.payment_value) AS payments FROM olist_order_items_dataset i JOIN olist_order_payments_dataset p ON i.order_id = p.order_id')
if (m2m.warning.includes('Many-to-many')) ok(`many-to-many join: "${m2m.first}" with warning`)
else fail(`many-to-many join had no warning: ${JSON.stringify(m2m)}`)
if (shots) await page.screenshot({ path: path.join(shots, '8-query-many-to-many.png') })
const inSub = await runSql('SELECT count(*) AS n FROM (SELECT i.order_id FROM olist_order_items_dataset i JOIN olist_order_payments_dataset p ON i.order_id = p.order_id) x')
if (inSub.warning.includes('Many-to-many')) ok('many-to-many join inside a subquery is warned about')
else fail(`subquery join had no warning: ${JSON.stringify(inSub)}`)
const oneSide = await runSql('SELECT sum(o.freight) AS f FROM (SELECT order_id, 1 AS freight FROM olist_orders_dataset) o JOIN olist_order_items_dataset i ON o.order_id = i.order_id')
if (oneSide.warning.includes('One-to-many')) ok('one-to-many join that sums the "one" side is warned about')
else fail(`one-to-many sum had no warning: ${JSON.stringify(oneSide)}`)

// Chart fixes: a missing month is a gap with a note, months read "Sep 2016", the title reads "orders by month".
const months = await runSql("SELECT date_trunc('month', order_purchase_timestamp) AS month, count(*) AS orders FROM olist_orders_dataset GROUP BY 1 ORDER BY 1")
if (months.first === '1 Sep 2016 4') ok(`month labels: first row "${months.first}"`)
else fail(`month labels: ${JSON.stringify(months)}`)
await page.locator('.panel.results').getByRole('tab', { name: 'Chart' }).click()
await page.getByTestId('chart').locator('canvas').first().waitFor({ timeout: 10_000 })
const title = await page.getByTestId('chart-title').innerText()
const notes = (await page.getByTestId('chart-note').allInnerTexts()).join(' | ')
if (title === 'orders by month') ok(`chart title: "${title}"`)
else fail(`chart title: "${title}"`)
if (notes.includes('1 month has no rows in the result: Nov 2016') && notes.includes('* Sep 2016, Sep 2018 and Oct 2018 may be incomplete')) ok(`chart notes: ${notes}`)
else fail(`chart notes: ${notes}`)
if (shots) await page.screenshot({ path: path.join(shots, '9-chart-gap.png') })
await layout('chart-gap')

// 4C: the question box is on, and the card of what is sent to Gemini loads without any AI call.
await page.getByRole('tab', { name: 'Ask' }).click()
if (await page.getByRole('button', { name: 'Ask', exact: true }).isVisible()) ok('question box and Ask button are shown')
else fail('no Ask button')
await page.getByText('What TraceTale sends to Gemini').click()
await page.getByTestId('sent-card').waitFor({ timeout: 120_000 })
const sent = await page.getByTestId('sent-card').innerText()
const card = JSON.parse(sent)
const allCols = card.tables.flatMap((t) => t.columns)
const leaks = allCols.filter((c) => (c.kind === 'id' || c.kind === 'free text') && c.common_values)
if (card.tables.length && !leaks.length && !sent.includes('review_comment_message": "') ) ok(`sent card: ${card.tables.length} tables, ${card.joins.length} joins, no values from IDs or free text`)
else fail(`sent card leaks values: ${JSON.stringify(leaks).slice(0, 200)}`)
if (shots) await page.screenshot({ path: path.join(shots, '10-ask-sent.png') })
await layout('ask')

// Fix 6: shares read as 97.0%, money has two decimals.
const share = await runSql("SELECT avg(CASE WHEN order_status = 'delivered' THEN 1.0 ELSE 0.0 END) AS delivered_share FROM olist_orders_dataset")
if (share.first === '1 97.0%') ok(`share shown as a percentage: "${share.first}"`)
else fail(`share: ${JSON.stringify(share)}`)
const money = await runSql('SELECT sum(price) AS revenue FROM olist_order_items_dataset')
if (money.first === '1 13,591,643.70') ok(`money shown with two decimals: "${money.first}"`)
else fail(`money: ${JSON.stringify(money)}`)
// Fix 3: every result says which question it answers, or that it came from the SQL box.
const sqlQuestion = await page.locator('.panel.results').getByTestId('result-question').innerText()
if (sqlQuestion.includes('Your SQL query')) ok(`result names its source: "${sqlQuestion}"`)
else fail(`result source: "${sqlQuestion}"`)

// Fix 1: "sales" is asked about by TraceTale's code, before any AI call, with options the data supports.
await page.getByRole('tab', { name: 'Ask' }).click()
await page.locator('#question').fill('What were total sales in 2017?')
await page.getByRole('button', { name: 'Ask', exact: true }).click()
await page.getByTestId('clarify').waitFor({ timeout: 60_000 })
const clarify = await page.getByTestId('clarify').innerText()
const sentLine = await page.getByTestId('ask-card').getByText(/^Sent to Gemini/).innerText()
if (clarify.includes('asked by TraceTale') && clarify.includes('without freight') && clarify.includes('plus freight') &&
    clarify.includes('Use this meaning for every question')) ok('"sales" is asked about by code, with freight in or out')
else fail(`clarify: ${clarify}`)
if (sentLine.includes('nothing was sent')) ok(`no AI call for the question back: "${sentLine}"`)
else fail(`question back made an AI call: "${sentLine}"`)
// Fix 3: the Results panel shows this question with no result yet, never the last SQL result.
const noResult = await page.locator('.panel.results').getByTestId('no-result').innerText()
if (noResult.includes('What were total sales in 2017?') && noResult.includes('No result yet')) ok('Results panel: no old result for a question waiting for an answer')
else fail(`Results panel while waiting: ${noResult}`)
if (shots) await page.screenshot({ path: path.join(shots, '11-ask-sales-clarify.png') })
await layout('ask-clarify')

const closed = app.waitForEvent('close')
await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find((w) => w.isVisible())?.close())
await closed
console.log(failed ? 'UI CHECK FAILED' : 'UI CHECK PASSED')
process.exit(failed ? 1 : 0)
