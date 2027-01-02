// 4E: "Explain a change". The user picks a measure, two months and one column to split by; the engine
// splits the change by segment in code (no AI). Every number can be clicked to see its formula, inputs and SQL.

import { useEffect, useMemo, useState } from 'react'
import { call, Job, waitForJob } from './api'

interface Edge {
  from_table: string
  from_column: string
  to_table: string
  to_column: string
  relationship: string
}

interface Place {
  table: string
  column: string
  path: Edge[]
  min?: string | null
  max?: string | null
  distinct?: number | null
  table_words?: string
}

interface TableOption {
  name: string
  words: string
  rows: number
  numbers: string[]
  dates: Place[]
  values: Record<string, string[]>
  splits: Place[]
}

interface Options {
  tables: TableOption[]
  min_rows: number
  max_segments: number
}

/** One number in the result, with how it was worked out. */
interface Fig {
  value: number | null
  text: string
  formula: string | null
  inputs: string[]
  query: 'segments' | 'totals'
  row: Record<string, unknown> | null
}

interface DriverRow {
  segment: string
  flags: string[]
  rows_a: Fig
  rows_b: Fig
  value_a?: Fig
  value_b?: Fig
  rate_a?: Fig
  rate_b?: Fig
  weight_a?: Fig
  weight_b?: Fig
  rate_part?: Fig
  mix_part?: Fig
  part: Fig
}

interface DriverResult {
  name: string
  definition: string
  unit: string
  kind: 'additive' | 'rate'
  period_a: { key: string; label: string }
  period_b: { key: string; label: string }
  split: { words: string }
  total: { a: Fig; b: Fig; change: Fig }
  check: { ok: boolean; sum_of_parts: Fig; total_change: Fig; difference: number; text: string; rate_part?: Fig; mix_part?: Fig }
  segments: DriverRow[]
  story: { text: string; fig?: Fig }[]
  method: string
  notes: string[]
  warnings: string[]
  sql: Record<string, string>
  min_rows: number
}

type Outcome = { ok: true; result: DriverResult } | { ok: false; kind: string; message: string }
type Kind = 'count' | 'sum' | 'average' | 'rate_after' | 'rate_equals'

const words = (name: string): string => name.replace(/_/g, ' ')
const placeLabel = (p: Place): string =>
  `${words(p.column)}${p.path.length ? ` (from ${p.table_words ?? words(p.table)}, via ${p.path.map((e) => words(e.from_column)).join(' then ')})` : ''}`

/** Every month from the first to the last date of a column: "2018-03". */
function monthsBetween(min?: string | null, max?: string | null): string[] {
  if (!min || !max) return []
  let y = Number(min.slice(0, 4))
  let m = Number(min.slice(5, 7))
  const endY = Number(max.slice(0, 4))
  const endM = Number(max.slice(5, 7))
  const out: string[] = []
  while ((y < endY || (y === endY && m <= endM)) && out.length < 600) {
    out.push(`${y}-${String(m).padStart(2, '0')}`)
    m += 1
    if (m > 12) {
      m = 1
      y += 1
    }
  }
  return out
}

const MONTH_NAMES = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')
const monthLabel = (k: string): string => `${MONTH_NAMES[Number(k.slice(5, 7)) - 1]} ${k.slice(0, 4)}`

function FigButton({ f, id, open, onOpen }: { f: Fig; id: string; open: string | null; onOpen: (id: string) => void }): React.JSX.Element {
  if (f.value === null) return <span className="muted">{f.text}</span>
  return (
    <button type="button" className={`traced value ${open === id ? 'open' : ''}`} title="Show how this was worked out" onClick={() => onOpen(id)}>
      {f.text}
    </button>
  )
}

function FigTrace({ f, sql }: { f: Fig; sql: Record<string, string> }): React.JSX.Element {
  return (
    <div className="trace small" data-testid="driver-trace">
      <p>
        <b>{f.text}</b> was worked out by TraceTale&apos;s code.
      </p>
      {f.formula && (
        <p>
          Formula: <span className="mono">{f.formula}</span>
        </p>
      )}
      {f.inputs.length > 0 && <p>Inputs: {f.inputs.join('; ')}</p>}
      {f.row && (
        <div className="trace-scroll">
          <table className="grid trace-row">
            <thead>
              <tr>
                {Object.keys(f.row).map((k) => (
                  <th key={k} className="mono">
                    {k}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              <tr>
                {Object.values(f.row).map((v, i) => (
                  <td key={i} className="mono">
                    {String(v)}
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </div>
      )}
      <p className="muted">{f.query === 'totals' ? 'Totals query (no split):' : 'Segments query:'}</p>
      <pre className="sql-block">{sql[f.query]}</pre>
    </div>
  )
}

function ResultView({ r }: { r: DriverResult }): React.JSX.Element {
  const [open, setOpen] = useState<string | null>(null)
  const figs = useMemo(() => {
    const m: Record<string, Fig> = {}
    r.story.forEach((s, i) => {
      if (s.fig) m[`story${i}`] = s.fig
    })
    for (const k of ['a', 'b', 'change'] as const) m[`total_${k}`] = r.total[k]
    m.check_sum = r.check.sum_of_parts
    m.check_total = r.check.total_change
    if (r.check.rate_part) m.check_rate = r.check.rate_part
    if (r.check.mix_part) m.check_mix = r.check.mix_part
    r.segments.forEach((row, i) => {
      for (const [k, v] of Object.entries(row)) if (v && typeof v === 'object' && 'text' in v) m[`seg${i}_${k}`] = v as Fig
    })
    return m
  }, [r])
  const toggle = (id: string): void => setOpen(open === id ? null : id)
  const shown = open ? figs[open] : undefined
  const F = ({ id }: { id: string }): React.JSX.Element => (figs[id] ? <FigButton f={figs[id]} id={id} open={open} onOpen={toggle} /> : <span>–</span>)
  const rate = r.kind === 'rate'
  const la = r.period_a.label
  const lb = r.period_b.label
  return (
    <section className="driver-result" data-testid="driver-result">
      <h3>{r.name[0].toUpperCase() + r.name.slice(1)}</h3>
      <p className="small" data-testid="driver-definition">
        <b>Definition:</b> {r.definition}
      </p>
      {r.warnings.map((w) => (
        <div key={w} className="join-warning small" role="note" data-testid="driver-warning">
          <strong>Warning:</strong> {w}
        </div>
      ))}
      <p className="summary-text" data-testid="driver-story">
        {r.story.map((s, i) => (s.fig ? <F key={i} id={`story${i}`} /> : <span key={i}>{s.text}</span>))}
      </p>
      <p className="small muted">Written by TraceTale&apos;s code, not by the AI. Click a number to see how it was worked out.</p>
      <div className={`driver-check small ${r.check.ok ? 'ok' : ''}`} data-testid="driver-check">
        <b>Check:</b> the parts of all segments add up to <F id="check_sum" />; the total change from a separate query with no
        split is <F id="check_total" />. Difference: {r.check.difference.toExponential(1)}.
        {rate && (
          <>
            {' '}
            Own rates: <F id="check_rate" />; mix: <F id="check_mix" />.
          </>
        )}
      </div>
      {shown && <FigTrace f={shown} sql={r.sql} />}
      <details className="small" open>
        <summary>Method</summary>
        <p>{r.method}</p>
      </details>
      <div className="summary-notes">
        <h5>Notes</h5>
        <ul className="small" data-testid="driver-notes">
          {r.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      </div>
      <div className="preview-scroll driver-table" tabIndex={0} aria-label="Segments">
        <table className="grid">
          <thead>
            <tr>
              <th>{r.split.words}</th>
              <th className="num">{r.unit} in {la}</th>
              <th className="num">{r.unit} in {lb}</th>
              <th className="num">{rate ? `Rate ${la}` : la}</th>
              <th className="num">{rate ? `Rate ${lb}` : lb}</th>
              {rate && <th className="num">Share of rows {la}</th>}
              {rate && <th className="num">Share of rows {lb}</th>}
              {rate && <th className="num">Own rate part</th>}
              {rate && <th className="num">Mix part</th>}
              <th className="num">Part of the change</th>
              <th>Flags</th>
            </tr>
          </thead>
          <tbody>
            {r.segments.map((row, i) => (
              <tr key={row.segment} data-testid="driver-row">
                <td>{row.segment}</td>
                <td className="num">
                  <F id={`seg${i}_rows_a`} />
                </td>
                <td className="num">
                  <F id={`seg${i}_rows_b`} />
                </td>
                <td className="num">
                  <F id={`seg${i}_${rate ? 'rate_a' : 'value_a'}`} />
                </td>
                <td className="num">
                  <F id={`seg${i}_${rate ? 'rate_b' : 'value_b'}`} />
                </td>
                {rate && (
                  <td className="num">
                    <F id={`seg${i}_weight_a`} />
                  </td>
                )}
                {rate && (
                  <td className="num">
                    <F id={`seg${i}_weight_b`} />
                  </td>
                )}
                {rate && (
                  <td className="num">
                    <F id={`seg${i}_rate_part`} />
                  </td>
                )}
                {rate && (
                  <td className="num">
                    <F id={`seg${i}_mix_part`} />
                  </td>
                )}
                <td className="num">
                  <F id={`seg${i}_part`} />
                </td>
                <td className={row.flags.length ? 'warn-text small' : 'small'}>{row.flags.join(', ')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details className="small">
        <summary>SQL (written by TraceTale, read-only)</summary>
        {Object.entries(r.sql).map(([k, v]) => (
          <div key={k}>
            <p className="muted">{k}</p>
            <pre className="sql-block">{v}</pre>
          </div>
        ))}
      </details>
    </section>
  )
}

export function ExplainView({ tablesKey }: { tablesKey: string }): React.JSX.Element {
  const [opts, setOpts] = useState<Options>()
  const [loadError, setLoadError] = useState<string>()
  const [tableName, setTableName] = useState('')
  const [kind, setKind] = useState<Kind>('rate_after')
  const [column, setColumn] = useState('')
  const [late, setLate] = useState('')
  const [due, setDue] = useState('')
  const [compare, setCompare] = useState<'days' | 'times'>('days')
  const [value, setValue] = useState('')
  const [dateIdx, setDateIdx] = useState(0)
  const [splitIdx, setSplitIdx] = useState(0)
  const [a, setA] = useState('')
  const [b, setB] = useState('')
  const [job, setJob] = useState<Job>()
  const [result, setResult] = useState<DriverResult>()
  const [error, setError] = useState<string>()

  useEffect(() => {
    setOpts(undefined)
    call<{ options: Options }>('driverOptions')
      .then((r) => setOpts(r.options))
      .catch((e: Error) => setLoadError(e.message))
  }, [tablesKey])

  const table = opts?.tables.find((t) => t.name === tableName) ?? opts?.tables[0]
  const ownDates = (table?.dates ?? []).filter((d) => d.path.length === 0)
  const date = table?.dates[dateIdx]
  const split = table?.splits[splitIdx]
  const months = monthsBetween(date?.min, date?.max)
  const categoryCols = Object.keys(table?.values ?? {})

  // Keep every pick valid when the table or measure changes.
  useEffect(() => {
    if (!table) return
    if (kind === 'sum' || kind === 'average') {
      if (!table.numbers.includes(column)) setColumn(table.numbers[0] ?? '')
    } else if (kind === 'rate_equals') {
      if (!categoryCols.includes(column)) setColumn(categoryCols[0] ?? '')
    }
    if (kind === 'rate_after') {
      if (!ownDates.some((d) => d.column === late)) setLate(ownDates[0]?.column ?? '')
      if (!ownDates.some((d) => d.column === due)) setDue(ownDates[1]?.column ?? '')
    }
    if (dateIdx >= table.dates.length) setDateIdx(0)
    if (splitIdx >= table.splits.length) setSplitIdx(0)
  }, [table, kind]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (kind === 'rate_equals' && table && !(table.values[column] ?? []).includes(value)) setValue(table.values[column]?.[0] ?? '')
  }, [table, kind, column]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!months.includes(a)) setA(months[Math.max(0, months.length - 3)] ?? '')
    if (!months.includes(b)) setB(months[months.length - 1] ?? '')
  }, [months.join(',')]) // eslint-disable-line react-hooks/exhaustive-deps

  const ready =
    !!table &&
    !!date &&
    !!split &&
    !!a &&
    !!b &&
    a !== b &&
    (kind === 'count' ||
      ((kind === 'sum' || kind === 'average') && !!column) ||
      (kind === 'rate_after' && !!late && !!due && late !== due) ||
      (kind === 'rate_equals' && !!column && !!value))
  const running = job?.state === 'running'

  async function run(): Promise<void> {
    if (!table || !date || !split) return
    setError(undefined)
    setResult(undefined)
    const measure: { kind: string } & Record<string, string> = { kind }
    if (kind === 'sum' || kind === 'average') measure.column = column
    if (kind === 'rate_after') Object.assign(measure, { late, due, compare })
    if (kind === 'rate_equals') Object.assign(measure, { column, value })
    try {
      const start = await call<{ job: Job<Outcome> }>('drivers', undefined, {
        table: table.name,
        measure,
        date: { table: date.table, column: date.column, path: date.path },
        split: { table: split.table, column: split.column, path: split.path },
        period_a: a,
        period_b: b
      })
      const done = await waitForJob(start.job, setJob)
      const out = done.result as Outcome | undefined
      if (done.state !== 'done' || !out) setError(done.error ?? 'The analysis failed.')
      else if (!out.ok) setError(out.message)
      else setResult(out.result)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (loadError) return <div className="view query-error small">{loadError}</div>
  if (!opts) return <div className="view muted">Loading the columns you can use…</div>
  if (!opts.tables.length)
    return (
      <div className="view center empty-state">
        <h2>Start by adding data</h2>
      </div>
    )
  return (
    <div className="view explain-view" data-testid="explain-view">
      <section className="explain-form">
        <h3>Explain a change</h3>
        <p className="muted small">
          TraceTale&apos;s code splits the change between two months by the segments of one column, and checks that the parts add
          up to the total change. Nothing is sent to the AI.
        </p>
        <div className="explain-grid">
          <label className="small" htmlFor="ex-table">
            Count each row of
          </label>
          <select id="ex-table" value={table?.name} onChange={(e) => setTableName(e.target.value)}>
            {opts.tables.map((t) => (
              <option key={t.name} value={t.name}>
                {t.words} ({t.rows.toLocaleString('en-US')} rows)
              </option>
            ))}
          </select>
          <label className="small" htmlFor="ex-kind">
            Measure
          </label>
          <select id="ex-kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
            <option value="count">Number of rows (additive)</option>
            <option value="sum" disabled={!table?.numbers.length}>
              Sum of a number column (additive)
            </option>
            <option value="average" disabled={!table?.numbers.length}>
              Average of a number column (rate)
            </option>
            <option value="rate_after" disabled={ownDates.length < 2}>
              Share of rows where one date is after another (rate)
            </option>
            <option value="rate_equals" disabled={!categoryCols.length}>
              Share of rows with one value (rate)
            </option>
          </select>
          {(kind === 'sum' || kind === 'average') && (
            <>
              <label className="small" htmlFor="ex-col">
                Column
              </label>
              <select id="ex-col" value={column} onChange={(e) => setColumn(e.target.value)}>
                {table?.numbers.map((c) => (
                  <option key={c} value={c}>
                    {words(c)}
                  </option>
                ))}
              </select>
            </>
          )}
          {kind === 'rate_after' && (
            <>
              <label className="small" htmlFor="ex-late">
                Share where
              </label>
              <select id="ex-late" value={late} onChange={(e) => setLate(e.target.value)}>
                {ownDates.map((d) => (
                  <option key={d.column} value={d.column}>
                    {words(d.column)}
                  </option>
                ))}
              </select>
              <label className="small" htmlFor="ex-due">
                is after
              </label>
              <select id="ex-due" value={due} onChange={(e) => setDue(e.target.value)}>
                {ownDates.map((d) => (
                  <option key={d.column} value={d.column}>
                    {words(d.column)}
                  </option>
                ))}
              </select>
              <label className="small" htmlFor="ex-compare">
                Compare
              </label>
              <select id="ex-compare" value={compare} onChange={(e) => setCompare(e.target.value as 'days' | 'times')}>
                <option value="days">Whole days (the same day is not after)</option>
                <option value="times">Exact times</option>
              </select>
            </>
          )}
          {kind === 'rate_equals' && (
            <>
              <label className="small" htmlFor="ex-vcol">
                Share where
              </label>
              <select id="ex-vcol" value={column} onChange={(e) => setColumn(e.target.value)}>
                {categoryCols.map((c) => (
                  <option key={c} value={c}>
                    {words(c)}
                  </option>
                ))}
              </select>
              <label className="small" htmlFor="ex-value">
                is
              </label>
              <select id="ex-value" value={value} onChange={(e) => setValue(e.target.value)}>
                {(table?.values[column] ?? []).map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </>
          )}
          <label className="small" htmlFor="ex-date">
            Month set by
          </label>
          <select id="ex-date" value={dateIdx} onChange={(e) => setDateIdx(Number(e.target.value))}>
            {table?.dates.map((d, i) => (
              <option key={i} value={i}>
                {placeLabel(d)}
              </option>
            ))}
          </select>
          <label className="small" htmlFor="ex-a">
            Compare month
          </label>
          <select id="ex-a" value={a} onChange={(e) => setA(e.target.value)}>
            {months.map((m) => (
              <option key={m} value={m}>
                {monthLabel(m)}
              </option>
            ))}
          </select>
          <label className="small" htmlFor="ex-b">
            with month
          </label>
          <select id="ex-b" value={b} onChange={(e) => setB(e.target.value)}>
            {months.map((m) => (
              <option key={m} value={m}>
                {monthLabel(m)}
              </option>
            ))}
          </select>
          <label className="small" htmlFor="ex-split">
            Split by
          </label>
          <select id="ex-split" value={splitIdx} onChange={(e) => setSplitIdx(Number(e.target.value))}>
            {table?.splits.map((s, i) => (
              <option key={i} value={i}>
                {placeLabel(s)}
                {s.distinct ? ` (${s.distinct} values)` : ''}
              </option>
            ))}
          </select>
        </div>
        {table && table.splits.length === 0 && (
          <p className="small warn-text">
            This table has no column to split by: TraceTale lists columns with at most {opts.max_segments} values, in this table or
            a table joined to it.
          </p>
        )}
        <div className="row-actions">
          <button className="btn" disabled={!ready || running} onClick={() => void run()}>
            {running ? 'Working…' : 'Explain the change'}
          </button>
          {a === b && a && <span className="small warn-text">Pick two different months.</span>}
        </div>
        {error && (
          <div className="query-error small" role="alert" data-testid="driver-error">
            <strong>No result:</strong> {error}
          </div>
        )}
      </section>
      {result && <ResultView key={JSON.stringify([result.period_a, result.period_b, result.name, result.split])} r={result} />}
    </div>
  )
}
