import { useCallback, useEffect, useRef, useState } from 'react'
import { fmt, Issue, Job, JoinSuggestion, KIND_LABELS, pct, Preview, TableInfo, TableProfile } from './api'

// ---------------------------------------------------------------- splitter

/** Drag handle between two panels. Also works with the arrow keys. */
export function Splitter({ onResize, label }: { onResize: (dx: number) => void; label: string }): React.JSX.Element {
  const start = useRef<number | null>(null)
  const move = useCallback(
    (e: PointerEvent) => {
      if (start.current === null) return
      onResize(e.clientX - start.current)
      start.current = e.clientX
    },
    [onResize]
  )
  const up = useCallback(() => {
    start.current = null
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    document.body.classList.remove('resizing')
  }, [move])
  return (
    <div
      className="splitter"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      tabIndex={0}
      onPointerDown={(e) => {
        start.current = e.clientX
        document.body.classList.add('resizing')
        window.addEventListener('pointermove', move)
        window.addEventListener('pointerup', up)
      }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') onResize(-16)
        if (e.key === 'ArrowRight') onResize(16)
      }}
    />
  )
}

// ---------------------------------------------------------------- cells

/** A value exactly as stored. Leading/trailing spaces are kept visible; empty cells are marked. */
export function Cell({ value }: { value: string | null }): React.JSX.Element {
  if (value === null) return <span className="empty-cell">empty</span>
  if (value === '') return <span className="empty-cell">""</span>
  const lead = value.match(/^\s+/)?.[0] ?? ''
  const trail = value.length > lead.length ? (value.match(/\s+$/)?.[0] ?? '') : ''
  const core = value.slice(lead.length, value.length - trail.length)
  return (
    <span className="cell-text" title={value}>
      {lead && <span className="ws" aria-label={`${lead.length} leading spaces`}>{'·'.repeat(lead.length)}</span>}
      {core}
      {trail && <span className="ws" aria-label={`${trail.length} trailing spaces`}>{'·'.repeat(trail.length)}</span>}
    </span>
  )
}

// ---------------------------------------------------------------- files

export function FilePanel(props: {
  tables: TableInfo[]
  selected: string | null
  onSelect: (id: string) => void
  onRemove: (id: string) => void
  onPick: () => void
  onDrop: (files: File[]) => void
  busy: boolean
}): React.JSX.Element {
  const [over, setOver] = useState(false)
  return (
    <aside className="panel files" aria-label="Files">
      <div className="panel-head">
        <h2>Files</h2>
        <span className="muted small">{props.tables.length ? `${props.tables.length} tables` : ''}</span>
      </div>
      <ul className="file-list">
        {props.tables.map((t) => (
          <li key={t.id}>
            <button
              type="button"
              className={`file-item ${t.id === props.selected ? 'selected' : ''}`}
              onClick={() => props.onSelect(t.id)}
              title={t.source_path}
            >
              <span className="file-name">{t.display_name}</span>
              <span className="file-meta">
                {fmt(t.rows)} rows · {t.columns.length} columns
              </span>
            </button>
            <button type="button" className="icon-btn" aria-label={`Remove ${t.display_name}`} onClick={() => props.onRemove(t.id)}>
              ×
            </button>
          </li>
        ))}
      </ul>
      <div
        className={`drop-zone ${over ? 'over' : ''}`}
        onDragOver={(e) => {
          e.preventDefault()
          setOver(true)
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault()
          setOver(false)
          if (e.dataTransfer.files.length) props.onDrop(Array.from(e.dataTransfer.files))
        }}
      >
        <strong>Drop files here</strong>
        <span className="muted small">CSV, Excel, Parquet or SQLite</span>
        <button type="button" className="btn secondary" onClick={props.onPick} disabled={props.busy}>
          Add files…
        </button>
        <span className="muted small">Original files are only read, never changed.</span>
      </div>
    </aside>
  )
}

// ---------------------------------------------------------------- overview

export function Overview({ table, profile }: { table: TableInfo; profile?: TableProfile }): React.JSX.Element {
  const types = new Map(profile?.columns.map((c) => [c.name, c]))
  return (
    <div className="view">
      <div className="summary-row">
        <Stat label="Rows" value={fmt(table.rows)} />
        <Stat label="Columns" value={fmt(table.columns.length)} />
        <Stat label="Issues found" value={profile ? fmt(profile.issues.length) : '…'} />
      </div>
      <p className="muted small path" title={table.source_path}>
        Source: {table.source_path}
        {table.source_part ? ` › ${table.source_part}` : ''}
      </p>
      <table className="grid compact">
        <thead>
          <tr>
            <th>Column</th>
            <th>Looks like</th>
            <th className="num">Missing</th>
            <th className="num">Distinct</th>
          </tr>
        </thead>
        <tbody>
          {table.columns.map((c) => {
            const p = types.get(c)
            return (
              <tr key={c}>
                <td className="mono">{c}</td>
                <td>{p ? <TypeBadge type={p.inferred_type} /> : <span className="muted">…</span>}</td>
                <td className="num">{p ? fmt(p.missing) : ''}</td>
                <td className="num">{p ? fmt(p.distinct) : ''}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="muted small">"Looks like" is detected for analysis only. Stored values are never converted.</p>
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }): React.JSX.Element {
  return (
    <div className="stat">
      <span className="stat-value">{value}</span>
      <span className="stat-label">{label}</span>
    </div>
  )
}

export function TypeBadge({ type }: { type: string }): React.JSX.Element {
  return <span className={`type type-${type}`}>{type}</span>
}

// ---------------------------------------------------------------- profile

export function ProfileView(props: { profile?: TableProfile; job?: Job; onRun: () => void }): React.JSX.Element {
  const { profile } = props
  if (!profile) {
    return (
      <div className="view center">
        {props.job?.state === 'running' ? <p className="muted">Profiling…</p> : <button className="btn" onClick={props.onRun}>Profile this table</button>}
        {props.job?.state === 'failed' && <p className="error-text">{props.job.error}</p>}
      </div>
    )
  }
  const byKind = new Map<string, number>()
  for (const i of profile.issues) byKind.set(i.kind, (byKind.get(i.kind) ?? 0) + 1)
  return (
    <div className="view">
      <div className="chips">
        {profile.issues.length === 0 && <span className="muted">No problems found by the checks.</span>}
        {[...byKind].map(([k, n]) => (
          <span key={k} className={`chip kind-${k}`}>
            {KIND_LABELS[k] ?? k} <b>{n}</b>
          </span>
        ))}
      </div>
      {profile.notes.map((n) => (
        <p key={n} className="muted small">
          {n}
        </p>
      ))}
      <table className="grid issues">
        <thead>
          <tr>
            <th>Problem</th>
            <th>Column</th>
            <th className="num">Rows</th>
            <th className="num">Share</th>
            <th>Examples (exact values)</th>
          </tr>
        </thead>
        <tbody>
          {profile.issues.map((i: Issue, n) => (
            <tr key={n}>
              <td>
                <span className={`dot-kind kind-${i.kind}`} aria-hidden="true" />
                {KIND_LABELS[i.kind] ?? i.kind}
                <div className="muted small">{i.detail}</div>
              </td>
              <td className="mono">{i.column ?? 'whole row'}</td>
              <td className="num">{fmt(i.count)}</td>
              <td className="num">{pct(i.share)}</td>
              <td>
                <div className="examples">
                  {i.examples.slice(0, 5).map((e, k) => (
                    <code key={k}>
                      <Cell value={e} />
                    </code>
                  ))}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">All figures are calculated by DuckDB queries on the loaded data.</p>
    </div>
  )
}

// ---------------------------------------------------------------- joins

export function JoinsView(props: {
  joins?: JoinSuggestion[]
  names: Map<string, string>
  job?: Job
  tableCount: number
  onRun: () => void
}): React.JSX.Element {
  if (props.tableCount < 2) return <div className="view center muted">Add at least two tables to see how they join.</div>
  return (
    <div className="view">
      <div className="view-actions">
        <button className="btn secondary" onClick={props.onRun} disabled={props.job?.state === 'running'}>
          {props.job?.state === 'running' ? 'Comparing…' : props.joins ? 'Check again' : 'Suggest joins'}
        </button>
      </div>
      {props.job?.state === 'failed' && <p className="error-text">{props.job.error}</p>}
      {props.joins && props.joins.length === 0 && <p className="muted">No columns with matching names and values were found.</p>}
      {props.joins && props.joins.length > 0 && (
        <table className="grid">
          <thead>
            <tr>
              <th>From</th>
              <th>To</th>
              <th className="num">Values matching</th>
              <th>Relationship</th>
            </tr>
          </thead>
          <tbody>
            {props.joins.map((j, n) => (
              <tr key={n}>
                <td>
                  <div className="small muted">{props.names.get(j.left_table)}</div>
                  <span className="mono">{j.left_column}</span>
                </td>
                <td>
                  <div className="small muted">{props.names.get(j.right_table)}</div>
                  <span className="mono">{j.right_column}</span>
                </td>
                <td className="num">{pct(j.overlap)}</td>
                <td>
                  {j.relationship}
                  {j.note && <div className="warn-text small">{j.note}</div>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- results panel

export function PreviewTable({ preview }: { preview?: Preview }): React.JSX.Element {
  if (!preview) return <p className="muted small pad">Select a table to see its first rows.</p>
  return (
    <div className="preview-wrap">
      <p className="muted small pad">
        First {fmt(preview.rows.length)} of {fmt(preview.total_rows)} rows, exactly as stored
      </p>
      <div className="preview-scroll" tabIndex={0} aria-label="Preview of the first rows">
        <table className="grid preview">
          <thead>
            <tr>
              <th className="num rownum">#</th>
              {preview.columns.map((c) => (
                <th key={c} className="mono">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {preview.rows.map((r, i) => (
              <tr key={i}>
                <td className="num rownum">{i + 1}</td>
                {r.map((v, k) => (
                  <td key={k} className="mono">
                    <Cell value={v} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export function JobList({ jobs, onStop }: { jobs: Job[]; onStop: (id: string) => void }): React.JSX.Element | null {
  const running = jobs.filter((j) => j.state === 'running')
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!running.length) return
    const t = setInterval(() => setNow(Date.now()), 500)
    return () => clearInterval(t)
  }, [running.length])
  void now
  if (!running.length) return null
  return (
    <div className="jobs" role="status" aria-live="polite">
      {running.map((j) => (
        <div key={j.id} className="job">
          <span className="spinner" aria-hidden="true" />
          {/* After 2 seconds, show which step is running. */}
          <span className="job-text">{j.seconds >= 2 ? `${j.step} (${Math.round(j.seconds)} s)` : 'Working…'}</span>
          <button type="button" className="btn small danger" onClick={() => onStop(j.id)}>
            Stop
          </button>
        </div>
      ))}
    </div>
  )
}
