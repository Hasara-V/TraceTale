import { describe, expect, it } from 'vitest'
import { buildCsp, SANDBOX_CSP } from '../../app/src/main/csp'
import { engineCommand } from '../../app/src/main/engine'
import { allowedFile, authHeaders, checkBody, ENGINE_ROUTES, resolveRoute } from '../../app/src/main/routes'
import { resolveSandboxFile } from '../../app/src/main/sandbox-paths'

describe('engine routes allow-list', () => {
  it('maps known names', () => {
    expect(resolveRoute('health')).toMatchObject({ method: 'GET', path: '/health' })
    expect(resolveRoute('llmTest')).toMatchObject({ method: 'POST', path: '/llm/test' })
  })

  it('refuses anything else, including shutdown and prototype keys', () => {
    for (const name of ['shutdown', '/health', 'toString', '__proto__', 'constructor', 42, null, undefined, {}]) {
      expect(resolveRoute(name)).toBeNull()
    }
  })

  it('sends the token as a bearer header', () => {
    expect(authHeaders('abc')).toEqual({ Authorization: 'Bearer abc' })
  })
})

describe('content security policy', () => {
  const prod = buildCsp(false)

  it('blocks network, plugins and inline code in the built app', () => {
    expect(prod).toContain("connect-src 'none'")
    expect(prod).toContain("script-src 'self';")
    expect(prod).toContain("object-src 'none'")
    expect(prod).toContain("frame-src 'none'")
    expect(prod).not.toContain('unsafe-inline')
    expect(prod).not.toContain('unsafe-eval')
    expect(prod).not.toContain('localhost')
  })

  it('only the dev build allows the Vite dev server', () => {
    const dev = buildCsp(true)
    expect(dev).toContain('ws://localhost:*')
    expect(dev).not.toContain("connect-src 'none'")
  })
})

describe('engine command', () => {
  it('uses the bundled exe when packaged, with paths that contain spaces', () => {
    const c = engineCommand(true, 'C:\\x', 'C:\\Program Files\\TraceTale\\resources')
    expect(c.command).toBe('C:\\Program Files\\TraceTale\\resources\\engine\\tracetale-engine.exe')
    expect(c.args).toEqual(['--parent-pid', String(process.pid)])
  })

  it('uses the venv python in development', () => {
    const c = engineCommand(false, 'D:\\Projects\\Data Science AI Agent\\tracetale\\app', '')
    expect(c.command).toBe('D:\\Projects\\Data Science AI Agent\\tracetale\\.venv\\Scripts\\python.exe')
    expect(c.args.slice(0, 2)).toEqual(['-m', 'engine.main'])
    expect(c.cwd).toBe('D:\\Projects\\Data Science AI Agent\\tracetale')
  })

  it('never puts a token on the command line', () => {
    const c = engineCommand(true, '', 'R')
    expect(c.args.join(' ')).not.toMatch(/token/i)
  })
})

describe('request bodies', () => {
  it('only the clean route takes a body: a short list of finding ids', () => {
    const clean = ENGINE_ROUTES.clean
    expect(checkBody(clean, { findings: ['wrong_type:qty', 'duplicate_rows:'] })).toEqual({
      findings: ['wrong_type:qty', 'duplicate_rows:']
    })
    for (const bad of [undefined, null, 'x', { findings: 'x' }, { findings: [1] }, { findings: [''] },
      { findings: Array(201).fill('a') }, { findings: ['a'.repeat(1001)] }]) {
      expect(checkBody(clean, bad)).toBeNull()
    }
  })

  it('refuses a body on every other route, including a save path', () => {
    expect(checkBody(ENGINE_ROUTES.cleanUndo, undefined)).toBeUndefined()
    expect(checkBody(ENGINE_ROUTES.cleanUndo, { path: 'C:\\orders.csv' })).toBeNull()
    expect(resolveRoute('cleanSave', { tableId: 't1' })).toBeNull() // saving goes through the dialog only
  })
})

describe('SQL request body', () => {
  it('the query route takes one SQL text of limited size, nothing else', () => {
    const query = ENGINE_ROUTES.query
    expect(checkBody(query, { sql: 'SELECT 1' })).toEqual({ sql: 'SELECT 1' })
    expect(checkBody(query, { sql: 'SELECT 1', path: 'C:\\x' })).toEqual({ sql: 'SELECT 1' }) // extra fields dropped
    for (const bad of [undefined, null, {}, { sql: '' }, { sql: '   ' }, { sql: 5 }, { sql: 'x'.repeat(20_001) }, { findings: ['a'] }]) {
      expect(checkBody(query, bad)).toBeNull()
    }
    expect(checkBody(ENGINE_ROUTES.clean, { sql: 'SELECT 1' })).toBeNull()
  })
})

describe('question request body', () => {
  it('the ask route takes one question and optional answers to questions back, nothing else', () => {
    const ask = ENGINE_ROUTES.ask
    expect(checkBody(ask, { question: 'Orders per month?', sql: 'DROP TABLE x' })).toEqual({ question: 'Orders per month?', remember: false })
    const clarification = { question: 'Revenue or items?', answer: 'Revenue', family: 'money', word: 'sales', extra: 'x' }
    expect(checkBody(ask, { question: 'Sales?', clarifications: [clarification], remember: true })).toEqual({
      question: 'Sales?',
      remember: true,
      clarifications: [{ question: 'Revenue or items?', answer: 'Revenue', family: 'money', word: 'sales' }]
    })
    expect(checkBody(ask, { question: 'Sales?', clarifications: [{ question: 'q', answer: 'a', family: '../x' }] })).toBeNull()
    expect(checkBody(ask, { question: 'Sales?', clarifications: Array(5).fill({ question: 'q', answer: 'a' }) })).toBeNull()
    expect(checkBody(ask, { question: 'Sales?', remember: 'yes' })).toBeNull()
    for (const bad of [undefined, {}, { question: '' }, { question: 7 }, { question: 'x'.repeat(1_001) },
      { question: 'Sales?', clarifications: [{ question: 'q' }] }, { question: 'Sales?', clarifications: 'Revenue' }]) {
      expect(checkBody(ask, bad)).toBeNull()
    }
    expect(checkBody(ENGINE_ROUTES.askRun, { question: 'x' })).toBeNull() // run takes no body
  })
})

describe('route parameters', () => {
  it('fills in checked ids', () => {
    expect(resolveRoute('tablePreview', { tableId: 't3' })?.path).toBe('/tables/t3/preview')
    expect(resolveRoute('job', { jobId: 'abc123' })?.path).toBe('/jobs/abc123')
  })

  it('refuses ids that could change the path', () => {
    for (const tableId of ['../shutdown', 't1/../../x', 't1?x=1', '', 'a'.repeat(65), 'x y']) {
      expect(resolveRoute('tablePreview', { tableId })).toBeNull()
    }
    expect(resolveRoute('tablePreview', {})).toBeNull()
    expect(resolveRoute('tablePreview', { tableId: 5 })).toBeNull()
  })

  it('accepts only data file types', () => {
    expect(allowedFile(String.raw`C:\Data Science AI Agent\orders.csv`)).toBe(true)
    expect(allowedFile(String.raw`D:\x\book.XLSX`)).toBe(true)
    const nul = String.fromCharCode(0)
    for (const p of [String.raw`C:\x\run.exe`, String.raw`C:\x\.env`, `C:/x/a.csv${nul}.exe`, 42, null]) {
      expect(allowedFile(p)).toBe(false)
    }
  })
})

describe('sandbox', () => {
  const root = String.raw`C:\Program Files\TraceTale\resources\sandbox`

  it('serves only files inside the sandbox folder', () => {
    expect(resolveSandboxFile(root, 'tt-sandbox://app/pyodide/pyodide.mjs')).toBe(root + String.raw`\pyodide\pyodide.mjs`)
    // The URL parser folds "../" into the path, so these stay inside the folder (and the files do not exist).
    for (const url of ['tt-sandbox://app/../../../.env', 'tt-sandbox://app/%2e%2e/%2e%2e/main.log']) {
      const file = resolveSandboxFile(root, url)
      expect(file === null || file.startsWith(root + '\\')).toBe(true)
    }
    // Backslash tricks, other hosts and other schemes are refused outright.
    for (const url of [
      'tt-sandbox://app/..%5c..%5c.env',
      'tt-sandbox://app/%5c..%5c..%5cmain.log',
      'tt-sandbox://other/index.html',
      'https://app/index.html',
      'tt-sandbox://app/',
      'not a url'
    ]) {
      expect(resolveSandboxFile(root, url)).toBeNull()
    }
  })

  it('sandbox policy allows WebAssembly but no network, eval or files', () => {
    expect(SANDBOX_CSP).toContain("script-src tt-sandbox: 'wasm-unsafe-eval'")
    expect(SANDBOX_CSP).toContain('connect-src tt-sandbox:')
    expect(SANDBOX_CSP).toContain("default-src 'none'")
    expect(SANDBOX_CSP).not.toMatch(/https?:|wss?:|file:|'unsafe-eval'|'unsafe-inline'|\*/)
  })
})

describe('driver analysis request body', () => {
  const route = ENGINE_ROUTES.drivers
  const good = {
    table: 'olist_orders_dataset',
    measure: { kind: 'rate_after', late: 'a', due: 'b', compare: 'days' },
    date: { table: 'olist_orders_dataset', column: 'order_purchase_timestamp', path: [] },
    split: {
      table: 'olist_customers_dataset',
      column: 'customer_state',
      path: [{ from_table: 'o', from_column: 'customer_id', to_table: 'c', to_column: 'customer_id', relationship: 'one-to-one' }]
    },
    period_a: '2018-01',
    period_b: '2018-03'
  }
  it('passes names through and drops anything extra', () => {
    const out = checkBody(route, { ...good, extra: 'x' }) as Record<string, unknown>
    expect(Object.keys(out).sort()).toEqual(['date', 'measure', 'period_a', 'period_b', 'split', 'table'])
    expect((out.split as { path: unknown[] }).path).toEqual([{ from_table: 'o', from_column: 'customer_id', to_table: 'c', to_column: 'customer_id' }])
  })
  it('refuses a bad shape', () => {
    for (const bad of [
      { ...good, period_a: '2018-13' },
      { ...good, measure: { kind: 'drop' } },
      { ...good, table: '' },
      { ...good, split: { ...good.split, path: [1, 2, 3] } },
      { ...good, measure: { kind: 'sum', column: 'x'.repeat(201) } }
    ])
      expect(checkBody(route, bad)).toBeNull()
  })
})
