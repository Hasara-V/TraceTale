// Typed helpers over the preload bridge. Values from the engine are shown exactly as stored.

export interface TableInfo {
  id: string
  display_name: string
  source_path: string
  source_part: string | null
  rows: number
  columns: string[]
}

export interface Preview {
  id: string
  columns: string[]
  stored_types: string[]
  rows: (string | null)[][]
  total_rows: number
}

export interface Issue {
  kind: string
  column: string | null
  count: number
  share: number
  detail: string
  examples: (string | null)[]
  related_column: string | null
}

export interface ColumnProfile {
  name: string
  stored_type: string
  inferred_type: string
  rows: number
  missing: number
  distinct: number
  stats: Record<string, unknown>
}

export interface TableProfile {
  table: string
  rows: number
  columns: ColumnProfile[]
  issues: Issue[]
  notes: string[]
}

export interface JoinSuggestion {
  left_table: string
  left_column: string
  right_table: string
  right_column: string
  overlap: number
  relationship: string
  note: string | null
}

export interface Job<T = unknown> {
  id: string
  kind: string
  state: 'running' | 'done' | 'failed' | 'cancelled'
  step: string
  seconds: number
  result?: T
  error?: string
}

interface Failure {
  ok: false
  message: string
}

const bridge = () => window.tracetale

function isFailure(x: unknown): x is Failure {
  return !!x && typeof x === 'object' && (x as Failure).ok === false
}

export async function call<T>(name: Parameters<typeof window.tracetale.engineRequest>[0], params?: Record<string, string>): Promise<T> {
  const res = await bridge().engineRequest(name, params)
  if (isFailure(res)) throw new Error(res.message)
  if (res && typeof res === 'object' && 'detail' in res) throw new Error('The engine rejected the request.')
  return res as T
}

/** Poll a job until it finishes. onUpdate sees every state, so the window can show the current step. */
export async function waitForJob<T>(job: Job<T>, onUpdate: (j: Job<T>) => void): Promise<Job<T>> {
  let current = job
  onUpdate(current)
  while (current.state === 'running') {
    await new Promise((r) => setTimeout(r, 300))
    current = await call<Job<T>>('job', { jobId: current.id })
    onUpdate(current)
  }
  return current
}

export const KIND_LABELS: Record<string, string> = {
  missing: 'Missing values',
  placeholder_missing: 'Placeholder for missing',
  outlier: 'Outliers',
  negative: 'Unexpected negatives',
  wrong_type: 'Wrong type',
  inconsistent_spelling: 'Inconsistent spelling',
  near_match: 'Possible misspelling',
  pattern: 'Unusual format',
  duplicate_rows: 'Duplicate rows',
  duplicate_key: 'Repeated ID',
  dependency: 'Broken rule',
  date_order: 'Dates out of order'
}

export const fmt = (n: number): string => n.toLocaleString('en-US')
export const pct = (x: number): string => (x < 0.001 && x > 0 ? '<0.1%' : `${(x * 100).toFixed(1)}%`)
