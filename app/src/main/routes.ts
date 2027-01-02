// The only engine calls the window may ask for. The renderer sends a name and
// simple parameters; the main process checks them, builds the path and adds the token.

export interface EngineRoute {
  method: 'GET' | 'POST' | 'DELETE'
  path: string // may contain :tableId, :jobId, :askId or :family
  timeoutMs: number
  body?: 'findings' | 'sql' | 'ask' | 'drivers' // ticked finding ids, one SQL text, one question, or one driver analysis
}

export const ENGINE_ROUTES = {
  health: { method: 'GET', path: '/health', timeoutMs: 5_000 },
  // Up to 3 rate-limit retries of about 30 s each, plus the call itself.
  llmTest: { method: 'POST', path: '/llm/test', timeoutMs: 150_000 },
  workspace: { method: 'GET', path: '/workspace', timeoutMs: 10_000 },
  tablePreview: { method: 'GET', path: '/tables/:tableId/preview', timeoutMs: 30_000 },
  tableProfile: { method: 'POST', path: '/tables/:tableId/profile', timeoutMs: 10_000 },
  tableRemove: { method: 'DELETE', path: '/tables/:tableId', timeoutMs: 10_000 },
  joins: { method: 'POST', path: '/workspace/joins', timeoutMs: 10_000 },
  explain: { method: 'POST', path: '/tables/:tableId/explain', timeoutMs: 10_000 },
  clean: { method: 'POST', path: '/tables/:tableId/clean', timeoutMs: 10_000, body: 'findings' },
  cleanDiscard: { method: 'POST', path: '/tables/:tableId/clean/discard', timeoutMs: 10_000 },
  cleanUndo: { method: 'POST', path: '/tables/:tableId/clean/undo', timeoutMs: 30_000 },
  query: { method: 'POST', path: '/workspace/query', timeoutMs: 10_000, body: 'sql' },
  queryTables: { method: 'GET', path: '/workspace/query-tables', timeoutMs: 30_000 },
  ask: { method: 'POST', path: '/workspace/ask', timeoutMs: 10_000, body: 'ask' },
  askRun: { method: 'POST', path: '/workspace/ask/:askId/run', timeoutMs: 10_000 },
  askContext: { method: 'GET', path: '/workspace/ask-context', timeoutMs: 120_000 },
  meaningForget: { method: 'DELETE', path: '/workspace/meanings/:family', timeoutMs: 10_000 },
  driverOptions: { method: 'GET', path: '/workspace/drivers/options', timeoutMs: 120_000 },
  drivers: { method: 'POST', path: '/workspace/drivers', timeoutMs: 10_000, body: 'drivers' },
  job: { method: 'GET', path: '/jobs/:jobId', timeoutMs: 10_000 },
  jobCancel: { method: 'POST', path: '/jobs/:jobId/cancel', timeoutMs: 10_000 }
} as const satisfies Record<string, EngineRoute>

export type EngineRouteName = keyof typeof ENGINE_ROUTES

// Ids are created by the engine: short letters/digits only, so nothing else can be injected into a path.
const ID = /^[A-Za-z0-9_-]{1,64}$/

export function resolveRoute(name: unknown, params: unknown = {}): EngineRoute | null {
  if (typeof name !== 'string' || !Object.hasOwn(ENGINE_ROUTES, name)) return null
  const route: EngineRoute = ENGINE_ROUTES[name as EngineRouteName]
  const p = (params && typeof params === 'object' ? params : {}) as Record<string, unknown>
  let ok = true
  const path = route.path.replace(/:(\w+)/g, (_m, key: string) => {
    const v = p[key]
    if (typeof v !== 'string' || !ID.test(v)) {
      ok = false
      return ''
    }
    return encodeURIComponent(v)
  })
  return ok ? { ...route, path } : null
}

const MAX_FINDINGS = 200
const MAX_FINDING_ID = 1_000
const MAX_SQL_CHARS = 20_000 // the engine checks the SQL itself; this only bounds the size
const MAX_QUESTION_CHARS = 1_000
const MAX_CLARIFY_CHARS = 500
const MAX_CLARIFICATIONS = 4
const FAMILY = /^[a-z]{1,20}$/

const text = (v: unknown, max: number): v is string => typeof v === 'string' && v.trim().length > 0 && v.length <= max
const NAME_CHARS = 200
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/
const MEASURES = ['count', 'sum', 'average', 'rate_after', 'rate_equals']

/** A join path from the options list: at most 2 steps of four names. */
function checkPath(v: unknown): unknown[] | null {
  if (!Array.isArray(v) || v.length > 2) return null
  const out = []
  for (const raw of v) {
    const e = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
    const keys = ['from_table', 'from_column', 'to_table', 'to_column'] as const
    if (!keys.every((k) => text(e[k], NAME_CHARS))) return null
    out.push(Object.fromEntries(keys.map((k) => [k, e[k]])))
  }
  return out
}

/** 4E: the shape of a driver analysis request. The engine checks every name against the options it lists. */
function checkDrivers(body: unknown): unknown {
  const b = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>
  const m = (b.measure && typeof b.measure === 'object' ? b.measure : {}) as Record<string, unknown>
  if (!text(b.table, NAME_CHARS) || typeof m.kind !== 'string' || !MEASURES.includes(m.kind)) return null
  if (typeof b.period_a !== 'string' || !MONTH.test(b.period_a) || typeof b.period_b !== 'string' || !MONTH.test(b.period_b)) return null
  const measure: Record<string, string> = { kind: m.kind }
  for (const k of ['column', 'late', 'due', 'compare', 'value']) {
    if (m[k] === undefined || m[k] === null) continue
    if (!text(m[k], NAME_CHARS)) return null
    measure[k] = m[k] as string
  }
  const place = (v: unknown): { table: string; column: string; path: unknown[] } | null => {
    const p = (v && typeof v === 'object' ? v : {}) as Record<string, unknown>
    const path = checkPath(p.path ?? [])
    return text(p.table, NAME_CHARS) && text(p.column, NAME_CHARS) && path ? { table: p.table, column: p.column, path } : null
  }
  const date = place(b.date)
  const split = place(b.split)
  if (!date || !split) return null
  return { table: b.table, measure, date, split, period_a: b.period_a, period_b: b.period_b }
}

/** Check a request body from the window. Returns the body to send, or null to refuse the request. */
export function checkBody(route: EngineRoute, body: unknown): unknown {
  if (!route.body) return body === undefined || body === null ? undefined : null
  if (route.body === 'drivers') return checkDrivers(body)
  if (route.body === 'ask') {
    const b = (body && typeof body === 'object' ? body : {}) as { question?: unknown; clarifications?: unknown; remember?: unknown }
    if (!text(b.question, MAX_QUESTION_CHARS)) return null
    if (b.remember !== undefined && typeof b.remember !== 'boolean') return null
    const out: { question: string; remember: boolean; clarifications?: unknown[] } = { question: b.question, remember: b.remember === true }
    if (b.clarifications === undefined || b.clarifications === null) return out
    if (!Array.isArray(b.clarifications) || b.clarifications.length > MAX_CLARIFICATIONS) return null
    const list = []
    for (const raw of b.clarifications) {
      const c = (raw && typeof raw === 'object' ? raw : {}) as { question?: unknown; answer?: unknown; family?: unknown; word?: unknown }
      if (!text(c.question, MAX_CLARIFY_CHARS) || !text(c.answer, MAX_CLARIFY_CHARS)) return null
      if (c.family !== undefined && (typeof c.family !== 'string' || !FAMILY.test(c.family))) return null
      if (c.word !== undefined && !text(c.word, 40)) return null
      list.push({ question: c.question, answer: c.answer, ...(c.family ? { family: c.family } : {}), ...(c.word ? { word: c.word } : {}) })
    }
    return { ...out, clarifications: list }
  }
  if (route.body === 'sql') {
    const sql = body && typeof body === 'object' ? (body as { sql?: unknown }).sql : undefined
    if (typeof sql !== 'string' || !sql.trim() || sql.length > MAX_SQL_CHARS) return null
    return { sql }
  }
  if (!body || typeof body !== 'object' || !Array.isArray((body as { findings?: unknown }).findings)) return null
  const findings = (body as { findings: unknown[] }).findings
  if (findings.length > MAX_FINDINGS) return null
  if (!findings.every((f) => typeof f === 'string' && f.length > 0 && f.length <= MAX_FINDING_ID)) return null
  return { findings: [...findings] }
}

export function authHeaders(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` }
}

export const ALLOWED_FILE_EXTENSIONS = [
  'csv', 'tsv', 'txt', 'xlsx', 'xlsm', 'xls', 'parquet', 'sqlite', 'sqlite3', 'db'
] as const

export function allowedFile(path: unknown): path is string {
  if (typeof path !== 'string' || path.length > 1000 || path.includes('\0')) return false
  const ext = path.split('.').pop()?.toLowerCase() ?? ''
  return (ALLOWED_FILE_EXTENSIONS as readonly string[]).includes(ext)
}
