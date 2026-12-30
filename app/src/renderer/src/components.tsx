import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import {
  CleanResult,
  Explanation,
  fmt,
  Issue,
  Job,
  JoinSuggestion,
  KIND_LABELS,
  pctOf,
  plural,
  Preview,
  SaveResult,
  TableInfo,
  TableProfile
} from './api'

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
        <span className="muted small">{props.tables.length ? plural(props.tables.length, 'table') : ''}</span>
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
              <span className="file-name">
                {t.display_name}
                {t.cleaned > 0 && <span className="cleaned-badge">Cleaned</span>}
              </span>
              <span className="file-meta">
                {plural(t.rows, 'row')} · {plural(t.columns.length, 'column')}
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

const GROUP_TEXT: Record<Issue['group'], { title: string; help: string }> = {
  likely_error: {
    title: 'Likely errors',
    help: 'Clear problems. Ticked fixes run only after you approve, on a copy. Fixes that remove a value start unticked.'
  },
  worth_checking: {
    title: 'Worth checking',
    help: 'These may be correct, for example a repeat customer or an order not delivered yet. The Cleaner never changes them unless you tick them.'
  }
}

export interface CleanerProps {
  table: TableInfo
  ticks: Record<string, boolean>
  onTick: (id: string, on: boolean) => void
  onApprove: () => void
  cleanJob?: Job
  clean?: CleanResult
  onSave: () => void
  onDiscard: () => void
  onUndo: () => void
  saved?: SaveResult
  busy: boolean
  explanations?: Record<string, Explanation>
  explainJob?: Job
  onExplain: () => void
}

export function ProfileView(props: { profile?: TableProfile; job?: Job; onRun: () => void } & CleanerProps): React.JSX.Element {
  const { profile } = props
  if (!profile) {
    return (
      <div className="view center">
        {props.saved?.path && <SavedBanner {...props} />}
        {props.job?.state === 'running' ? <p className="muted">Profiling…</p> : <button className="btn" onClick={props.onRun}>Profile this table</button>}
        {props.job?.state === 'failed' && <p className="error-text">{props.job.error}</p>}
      </div>
    )
  }
  const ticked = profile.issues.filter((i) => i.fix && props.ticks[i.id])
  const deletes = ticked.filter((i) => i.kind === 'duplicate_rows').reduce((n, i) => n + i.fix_rows, 0)
  const cells = ticked.filter((i) => i.kind !== 'duplicate_rows').reduce((n, i) => n + i.fix_rows, 0)
  const running = props.cleanJob?.state === 'running'
  return (
    // The approve bar sits below the scrolling area, so it can never cover a finding.
    <div className="profile-layout">
      <div className="view profile-view">
        {(props.table.cleaned > 0 || props.saved?.path) && <SavedBanner {...props} />}
        {props.clean && <CleanReview {...props} result={props.clean} profile={profile} />}
        <div className="view-actions row">
          <button className="btn secondary small" onClick={props.onExplain} disabled={props.explainJob?.state === 'running' || !profile.issues.length}>
            {props.explainJob?.state === 'running' ? 'Asking the AI…' : 'Explain findings with AI'}
          </button>
          <span className="muted small">Sends column names, counts and up to 5 example values per finding. Never the file.</span>
        </div>
        {props.explainJob?.state === 'failed' && <p className="error-text small">{props.explainJob.error}</p>}
        {profile.notes.map((n) => (
          <p key={n} className="muted small">
            {n}
          </p>
        ))}
        {profile.issues.length === 0 && <p className="muted">No problems found by the checks.</p>}
        {(['likely_error', 'worth_checking'] as const).map((g) => (
          <FindingGroup key={g} group={g} profile={profile} {...props} />
        ))}
        {props.cleanJob?.state === 'failed' && <p className="error-text">{props.cleanJob.error}</p>}
        <p className="muted small">All figures are calculated by DuckDB queries on the loaded data.</p>
      </div>
      {profile.issues.length > 0 && (
        <div className="approve-bar">
          <span className="small">
            {ticked.length === 0 ? (
              'Tick “Let the Cleaner fix this” on the findings you want fixed.'
            ) : (
              <>
                <b>{ticked.length}</b> ticked: changes up to <b>{plural(cells, 'cell')}</b>
                {deletes > 0 && (
                  <>
                    {' '}
                    and <b className="warn-text">deletes {plural(deletes, 'row')}</b>
                  </>
                )}
                . Runs on a copy; nothing is saved until you press Save.
              </>
            )}
          </span>
          <button className="btn" onClick={props.onApprove} disabled={!ticked.length || running || props.busy}>
            {running ? 'Cleaning a copy…' : 'Approve and run on the full table'}
          </button>
        </div>
      )}
    </div>
  )
}

function FindingGroup(props: { group: Issue['group']; profile: TableProfile } & CleanerProps): React.JSX.Element | null {
  const issues = props.profile.issues.filter((i) => i.group === props.group)
  if (!issues.length) return null
  const text = GROUP_TEXT[props.group]
  return (
    <section className={`finding-group group-${props.group}`} aria-label={text.title}>
      <h3>
        {text.title} <span className="count">{issues.length}</span>
      </h3>
      <p className="muted small">{text.help}</p>
      <table className="grid issues">
        <thead>
          <tr>
            <th className="tick-col">Fix</th>
            <th>Problem</th>
            <th>Column</th>
            <th className="num">Rows</th>
            <th className="num">Share</th>
          </tr>
        </thead>
        <tbody>
          {issues.map((i) => {
            const ex = props.explanations?.[i.id]
            const label = KIND_LABELS[i.kind] ?? i.kind
            return (
              <Fragment key={i.id}>
                <tr className="finding-main" data-finding={i.id}>
                  <td className="tick-col">
                    {i.fix ? (
                      <input
                        type="checkbox"
                        checked={!!props.ticks[i.id]}
                        onChange={(e) => props.onTick(i.id, e.target.checked)}
                        aria-label={`Let the Cleaner fix this: ${label} in ${i.column ?? 'whole rows'}`}
                        title="Let the Cleaner fix this"
                      />
                    ) : (
                      <span className="muted small" title="No automatic fix: TraceTale does not invent values.">
                        —
                      </span>
                    )}
                  </td>
                  <td className="problem">
                    <span className={`dot-kind kind-${i.kind}`} aria-hidden="true" />
                    {label}
                  </td>
                  <td className="mono col-name">{i.column ?? 'whole row'}</td>
                  <td className="num">{fmt(i.count)}</td>
                  <td className="num">{pctOf(i.count, props.profile.rows)}</td>
                </tr>
                <tr className="finding-detail" data-detail={i.id}>
                  <td />
                  <td colSpan={4}>
                    <div className="muted small">{i.detail}</div>
                    {i.examples.length > 0 && (
                      <div className="examples-line small">
                        <span className="muted">Flagged values:</span>
                        <div className="examples">
                          {i.examples.slice(0, 5).map((e, k) => (
                            <code key={k}>
                              <Cell value={e} />
                            </code>
                          ))}
                        </div>
                      </div>
                    )}
                    <div className={`small fix-text ${i.fix?.includes('removes the value') ? 'warn-text' : ''}`}>
                      {i.fix ? `Fix: ${i.fix}` : 'No automatic fix.'}
                    </div>
                    {i.fix_examples.length > 0 && <ProposedChanges issue={i} />}
                    {ex?.text && (
                      <div className="small ai-text">
                        <span className="ai-label">AI</span> {ex.text}
                      </div>
                    )}
                    {ex && !ex.text && ex.note && <div className="small muted">{ex.note}</div>}
                  </td>
                </tr>
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </section>
  )
}

/** What the fix would write, before anything is approved: "old → new". */
function ProposedChanges({ issue }: { issue: Issue }): React.JSX.Element {
  const more = issue.fix_pairs - issue.fix_examples.length
  return (
    <div className="proposed small">
      <span className="muted">Would change:</span>
      <ul>
        {issue.fix_examples.map((c, k) => (
          <li key={k}>
            <code className="before">
              <Cell value={c.before} />
            </code>
            <span aria-label="to"> → </span>
            <code className="after">
              <Cell value={c.after} />
            </code>
            <span className="muted"> ({plural(c.rows, 'row')})</span>
          </li>
        ))}
      </ul>
      {more > 0 && <span className="muted">and {plural(more, 'other change')}. The review after Approve lists them.</span>}
    </div>
  )
}

function SavedBanner(props: CleanerProps): React.JSX.Element {
  return (
    <div className="banner ok inline">
      <div>
        <strong>Cleaned: using the cleaned table.</strong>{' '}
        {props.saved?.path ? (
          <>
            Saved to <span className="mono">{props.saved.path}</span>, with the script{' '}
            <span className="mono">{props.saved.script_path}</span>.
            {props.saved.script_renamed && ' A script with the usual name already existed, so this one has a new name.'}
          </>
        ) : (
          <>Saved to <span className="mono">{props.table.saved_path}</span>.</>
        )}{' '}
        The original file was not changed.
      </div>
      <button className="btn secondary small" onClick={props.onUndo} disabled={props.busy}>
        Undo cleaning
      </button>
    </div>
  )
}

function CleanReview(props: CleanerProps & { result: CleanResult; profile: TableProfile }): React.JSX.Element {
  const r = props.result
  const box = useRef<HTMLElement>(null)
  // The results open at the top of the view; bring them into sight when they arrive.
  useEffect(() => {
    void box.current?.scrollIntoView({ block: 'start' }) // returns a Promise in new Chromium; never return it
  }, [r])
  const issue = new Map(props.profile.issues.map((i) => [i.id, i]))
  const rows: [string, number, number][] = [
    ['Rows', r.rows_before, r.rows_after],
    ['Columns', r.columns_before, r.columns_after],
    ['Empty cells', r.empty_before, r.empty_after]
  ]
  return (
    <section className="clean-review" aria-label="Cleaning results" ref={box}>
      <h3>Before and after (full table, not saved yet)</h3>
      <div className="review-top">
        <table className="grid compact before-after">
          <thead>
            <tr>
              <th />
              <th className="num">Before</th>
              <th className="num">After</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, a, b]) => (
              <tr key={label}>
                <td>{label}</td>
                <td className="num">{fmt(a)}</td>
                <td className={`num ${a !== b ? 'changed' : ''}`}>{fmt(b)}</td>
              </tr>
            ))}
            <tr>
              <td>Changed cells</td>
              <td className="num">—</td>
              <td className="num changed">{fmt(r.cells_changed)}</td>
            </tr>
          </tbody>
        </table>
        <div className="review-actions">
          <button className="btn" onClick={props.onSave} disabled={props.busy}>
            Save cleaned copy…
          </button>
          <button className="btn secondary" onClick={props.onDiscard} disabled={props.busy}>
            Discard
          </button>
          <span className="muted small">Saves a new CSV file and its cleaning script. The original is never changed.</span>
        </div>
      </div>
      {r.warnings.map((w) => (
        <p key={w} className="warn-text small">
          {w}
        </p>
      ))}
      {r.findings.map((f) => {
        const i = issue.get(f.id)
        return (
          <details key={f.id} className="finding-changes" open={f.examples.length > 0 && f.examples.length <= 5}>
            <summary>
              <b>{KIND_LABELS[f.kind] ?? f.kind}</b> {f.column && <span className="mono">{f.column}</span>}:{' '}
              {f.kind === 'duplicate_rows' ? `${plural(f.changed, 'row')} deleted` : `${plural(f.changed, 'cell')} changed`}
              {f.protected > 0 && <span className="muted"> · {fmt(f.protected)} protected</span>}
              {f.disagree > 0 && <span className="muted"> · {fmt(f.disagree)} skipped (fixes disagree)</span>}
              {f.taken > 0 && <span className="muted"> · {fmt(f.taken)} fixed by another finding</span>}
              {i?.fix && <span className="muted small"> — {i.fix}</span>}
            </summary>
            {f.examples.length > 0 && (
              <div className="table-scroll">
                <table className="grid compact changes">
                  <thead>
                    <tr>
                      <th className="num">Row</th>
                      <th>Column</th>
                      <th>Before</th>
                      <th>After</th>
                    </tr>
                  </thead>
                  <tbody>
                    {f.examples.map((c) => (
                      <tr key={`${c.row}-${c.column}`}>
                        <td className="num muted">{fmt(c.row)}</td>
                        <td className="mono">{c.column}</td>
                        <td className="mono before">
                          <Cell value={c.before} />
                        </td>
                        <td className="mono after">
                          <Cell value={c.after} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {f.changed > f.examples.length && f.kind !== 'duplicate_rows' && (
              <p className="muted small">First {f.examples.length} of {fmt(f.changed)} shown. The saved script lists every change.</p>
            )}
          </details>
        )
      })}
      {r.deleted_examples.length > 0 && (
        <details className="finding-changes">
          <summary>
            <b>Rows to delete</b> (identical in every column to an earlier row): first {fmt(r.deleted_examples.length)} of{' '}
            {plural(r.rows_deleted, 'row')}
          </summary>
          <div className="table-scroll">
            <table className="grid compact changes">
              <tbody>
                {r.deleted_examples.map((d) => (
                  <tr key={d.row}>
                    <td className="num muted">{fmt(d.row)}</td>
                    {d.values.map((v, k) => (
                      <td key={k} className="mono">
                        <Cell value={v} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
      <p className="muted small">Row = row number in the original file (1 = first data row), so every change can be traced.</p>
    </section>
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
      {/* Cards rather than a wide table, so every number stays readable without sideways scrolling. */}
      <ul className="join-list">
        {props.joins?.map((j, n) => (
          <li key={n} className={`join-card ${j.warning ? 'many-to-many' : ''}`} data-join={n}>
            <div className="join-sides">
              <span>
                <span className="small muted">{props.names.get(j.left_table)}</span> <span className="mono">{j.left_column}</span>
              </span>
              <span className="muted" aria-label="joins">
                ⟷
              </span>
              <span>
                <span className="small muted">{props.names.get(j.right_table)}</span> <span className="mono">{j.right_column}</span>
              </span>
            </div>
            <div className="join-stats">
              <div>
                <span className="stat-label">Exact match</span>
                <span className="big-num">{j.overlap_text}</span>
              </div>
              <div>
                <span className="stat-label">Relationship</span>
                <span>{j.relationship}</span>
              </div>
              <div>
                <span className="stat-label">Rows after join</span>
                <span className="big-num">{fmt(j.joined_rows)}</span>
                <span className="muted small">
                  from {fmt(j.left_rows)} and {plural(j.right_rows, 'row')}
                </span>
              </div>
            </div>
            {j.note && <div className="muted small">{j.note}</div>}
            {j.warning && (
              <div className="join-warning small" role="note">
                <strong>Warning:</strong> {j.warning}
                {j.biggest_key !== null && j.biggest_key_rows > 1 && (
                  <>
                    {' '}
                    The value <code>{j.biggest_key}</code> alone gives {plural(j.biggest_key_rows, 'joined row')}.
                  </>
                )}
              </div>
            )}
          </li>
        ))}
      </ul>
      <p className="muted small">
        “Exact match” compares values exactly as stored. Rows after join are counted from each key’s rows on both sides, before any join is run.
      </p>
    </div>
  )
}

// ---------------------------------------------------------------- results panel

export function PreviewTable({ preview, cleaned }: { preview?: Preview; cleaned?: boolean }): React.JSX.Element {
  if (!preview) return <p className="muted small pad">Select a table to see its first rows.</p>
  return (
    <div className="preview-wrap">
      <p className="muted small pad">
        {cleaned && <span className="cleaned-badge first">Cleaned</span>}
        First {fmt(preview.rows.length)} of {plural(preview.total_rows, 'row')}
        {cleaned ? ' of the cleaned table' : ', exactly as stored'}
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
