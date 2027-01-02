// Typed helpers over the preload bridge. Values from the engine are shown exactly as stored.

export interface TableInfo {
  id: string
  display_name: string
  source_path: string
  source_part: string | null
  rows: number
  columns: string[]
  encoding: string | null
  cleaned: number
  saved_path: string | null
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
  id: string
  group: 'likely_error' | 'worth_checking'
  fix: string | null
  fix_rows: number
  default_on: boolean
  fix_examples: { before: string | null; after: string | null; rows: number }[]
  fix_pairs: number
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
  overlap_text: string
  relationship: string
  left_rows: number
  right_rows: number
  joined_rows: number
  overlap_without_leading_zeros: number | null
  note: string | null
  warning: string | null
  biggest_key: string | null
  biggest_key_rows: number
}

export interface CellChange {
  row: number
  column: string
  before: string | null
  after: string | null
}

export interface FindingResult {
  id: string
  kind: string
  column: string | null
  changed: number
  protected: number
  disagree: number
  taken: number
  examples: CellChange[]
}

export interface CleanResult {
  table: string
  chosen: string[]
  rows_before: number
  rows_after: number
  columns_before: number
  columns_after: number
  cells_changed: number
  empty_before: number
  empty_after: number
  rows_deleted: number
  changed_by_column: Record<string, number>
  findings: FindingResult[]
  deleted_examples: { row: number; values: (string | null)[] }[]
  warnings: string[]
}

export interface SaveResult {
  ok: boolean
  cancelled?: boolean
  message?: string
  path?: string
  script_path?: string
  script_renamed?: boolean
  table?: TableInfo
}

export interface Explanation {
  text: string | null
  note: string | null
}

export interface TableUse {
  name: string
  table_id: string
  display_name: string
  version: 'original' | 'cleaned'
  cleaned_steps: number
}

export interface QueryRecord {
  id: string
  sql: string
  executed_sql: string
  columns: string[]
  types: string[]
  rows: (string | number | boolean | null)[][]
  shown_rows: number
  truncated: boolean
  total_rows: number | null
  row_limit: number
  ms: number
  tables: TableUse[]
  data_label: string
  row_note: string
  warnings: string[]
  created: string
  column_kinds: ('id' | 'number' | 'money' | 'share' | 'date' | 'text')[]
  axis: TimeAxis | null
}

export interface LeftOut {
  description: string
  condition: string
  table: string | null
  rows_left_out: number | null // counted by code; null when it could not be counted
  rows_total: number | null
  after_filters: boolean
  explained: boolean // false: a condition in the SQL that the plan does not list
  kind: 'condition' | 'declared' | 'join' | 'having'
  joined_with: string[]
  count_sql: string | null
  harmless: boolean // join rows that cannot change the answer: a note, no approval needed
}

export interface Meaning {
  family?: string
  word?: string
  question: string
  answer: string
  saved?: boolean // kept for this workspace
}

/** 4D: where one number in the summary comes from. */
export interface Trace {
  query: string
  sql: string
  row?: number | null
  columns?: string[]
  values?: string[] | null
  formula?: string | null
  inputs?: { ref: string; label: string; value: string }[]
  says?: string
  count_sql?: string[]
  written_by?: string
}

export interface SummarySegment {
  text: string
  ref?: string
  note?: string
  trace?: Trace
}

/** A note under the summary, written by TraceTale (never by the AI). */
export interface SummaryNote {
  key: 'meaning' | 'left_out' | 'join_rows' | 'missing_groups' | 'incomplete' | 'gaps' | 'join' | 'cut'
  text: string
  trace: Trace
}

export interface Summary {
  by: 'ai' | 'ai_rewrite' | 'code'
  label: string
  segments: SummarySegment[]
  notes: SummaryNote[]
  text: string
  problems: string[]
  rewrite_problems: string[]
  sent: unknown
  calls: number
}

/** 4C: one question, its plan in plain words, the checked SQL and (once run) its result. */
export interface AskRecord {
  id: string
  question: string
  clarification: Meaning[] | null
  status: 'plan' | 'clarify' | 'cannot_answer' | 'failed'
  model: string
  versions: Record<string, string>
  sent: string[]
  calls: number
  cached: number
  attempts: { sql: string | null; error: string }[]
  clarify_question: string | null
  options: string[]
  clarify_family: string | null // set when TraceTale's code asked about an unclear word
  clarify_word: string | null
  meanings: Meaning[]
  reason: string | null
  measure: { name: string; definition: string } | null
  tables: string[]
  grouping: string[] // read from the SQL by code; empty = one total
  filters: { description: string; condition: string }[]
  left_out: LeftOut[]
  assumptions: string[]
  sql: string | null
  chart: 'bar' | 'line' | 'none'
  warnings: string[]
  needs_approval: boolean
  approved: boolean
  query: QueryRecord | null
  summary: Summary | null
  groups: { checked: boolean; missing?: { label: string; rows: number; reason: string }[]; why?: string } | null
  error: string | null
  created: string
}

export type AskOutcome = { ok: true; ask: AskRecord } | { ok: false; kind: string; message: string }

/** The first column as time periods, worked out by the engine (engine/data/periods.py). */
export interface TimeAxis {
  unit: 'day' | 'week' | 'month' | 'year' | null
  labels: string[]
  periods: { label: string; row: number | null }[] | null // every period from first to last; row null = gap
  missing: string[]
  incomplete: string[]
  notes: string[]
}

/** A result value for display: separators for amounts (never IDs or codes), money with two decimals, shares as %. */
export function showValue(v: string | number | boolean | null, kind?: string): string {
  if (v === null) return ''
  if (typeof v !== 'number') return String(v)
  if (kind === 'money') return v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  if (kind === 'share') {
    const pct = v * 100
    if (pct > 0 && pct < 0.1) return '<0.1%'
    if (pct > 99.9 && pct < 100) return '>99.9%'
    return `${pct.toFixed(1)}%`
  }
  if (kind !== 'number') return String(v)
  return v.toLocaleString('en-US', { maximumFractionDigits: Math.abs(v) >= 1 ? 2 : 4 })
}

export type QueryOutcome = { ok: true; query: QueryRecord } | { ok: false; kind: string; message: string }

export interface QueryTable {
  name: string
  table_id: string
  display_name: string
  version: 'original' | 'cleaned'
  columns: { name: string; type: string }[]
}

const NUMERIC = /^(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|UHUGEINT|FLOAT|DOUBLE|DECIMAL)/
export const isNumericType = (t: string): boolean => NUMERIC.test(t)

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

export async function call<T>(
  name: Parameters<typeof window.tracetale.engineRequest>[0],
  params?: Record<string, string>,
  body?: Parameters<typeof window.tracetale.engineRequest>[2]
): Promise<T> {
  const res = await bridge().engineRequest(name, params, body)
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

/** "1 row", "2 rows", "1,000 rows". */
export const plural = (n: number, word: string, many?: string): string => `${fmt(n)} ${n === 1 ? word : (many ?? word + 's')}`

/** part/total as a percentage that never hides exceptions: never "100.0%" or "0.0%" when some rows differ. */
export function pctOf(part: number, total: number): string {
  if (total <= 0 || part <= 0) return '0%'
  if (part >= total) return '100%'
  const v = Math.round((part / total) * 1000) / 10
  if (v >= 100) return '>99.9%'
  if (v <= 0) return '<0.1%'
  return `${v.toFixed(1)}%`
}
