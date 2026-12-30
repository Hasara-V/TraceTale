// The split screen: questions and the read-only "Advanced: Run SQL" box in the middle,
// the result (table, chart, SQL) on the right. Every result says which data it used.

import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TitleComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef, useState } from 'react'
import { fmt, isNumericType, Job, QueryRecord, QueryTable } from './api'
import { Cell } from './components'

echarts.use([BarChart, LineChart, GridComponent, LegendComponent, TitleComponent, TooltipComponent, CanvasRenderer])

const CHART_POINTS = 200
const MAX_SERIES = 3

/** "Original data" / "Cleaned data", always next to a result. */
export function DataLabel({ q }: { q: QueryRecord }): React.JSX.Element {
  const cleaned = q.tables.some((t) => t.version === 'cleaned')
  const detail = q.tables.map((t) => `${t.name}: ${t.version === 'cleaned' ? 'cleaned' : 'original'}`).join(', ')
  return (
    <span className={`data-label ${cleaned ? 'cleaned' : 'original'}`} title={detail} data-testid="data-label">
      {q.data_label}
    </span>
  )
}

function RowNote({ q }: { q: QueryRecord }): React.JSX.Element {
  return (
    <p className={`small row-note ${q.truncated ? 'cut' : 'muted'}`} data-testid="row-note">
      {q.row_note}
    </p>
  )
}

function ResultHead({ q }: { q: QueryRecord }): React.JSX.Element {
  return (
    <div className="result-head">
      <div className="result-title">
        <DataLabel q={q} />
        <span className="mono small muted">{q.id}</span>
        <span className="small muted">{fmt(q.ms)} ms</span>
      </div>
      <RowNote q={q} />
      {q.warnings.map((w) => (
        <div key={w} className="join-warning small" role="note">
          <strong>Warning:</strong> {w}
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------- ask (middle)

export function AskView(props: {
  tables: QueryTable[]
  history: QueryRecord[]
  job?: Job
  error?: { kind: string; message: string }
  onRun: (sql: string) => void
  onShow: (q: QueryRecord) => void
  shown?: string
}): React.JSX.Element {
  const [sql, setSql] = useState('')
  const box = useRef<HTMLTextAreaElement>(null)
  const running = props.job?.state === 'running'
  const insert = (text: string): void => {
    const el = box.current
    if (!el) return setSql((s) => s + text)
    const next = el.value.slice(0, el.selectionStart) + text + el.value.slice(el.selectionEnd)
    setSql(next)
    el.focus()
  }
  return (
    <div className="view ask-view">
      <section className="ask-question">
        <label className="small muted" htmlFor="question">
          Ask about your data
        </label>
        <input id="question" className="text-input" placeholder="Why did late deliveries jump in March 2018?" disabled />
        <p className="muted small">Questions to the AI arrive in the next part. For now, use the read-only SQL box below.</p>
      </section>

      <details className="advanced" open>
        <summary>
          <b>Advanced: Run SQL</b> <span className="muted small">(read-only)</span>
        </summary>
        <p className="muted small">
          One SELECT only. Up to 1,000 rows are shown, and a cut result always says so. Changes, files and the network are
          blocked. Dates and numbers are typed from the profile; values that do not fit the type read as empty.
        </p>
        <textarea
          ref={box}
          className="sql-input mono"
          value={sql}
          spellCheck={false}
          aria-label="SQL query"
          placeholder="SELECT order_status, count(*) AS orders FROM olist_orders_dataset GROUP BY 1 ORDER BY 2 DESC"
          onChange={(e) => setSql(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && sql.trim() && !running) props.onRun(sql)
          }}
        />
        <div className="row-actions">
          <button className="btn" disabled={!sql.trim() || running} onClick={() => props.onRun(sql)}>
            {running ? 'Running…' : 'Run query'}
          </button>
          <span className="muted small">Ctrl+Enter</span>
        </div>
        {props.error && (
          <div className={`query-error small ${props.error.kind}`} role="alert" data-testid="query-error">
            <strong>{props.error.kind === 'blocked' ? 'Blocked:' : props.error.kind === 'timeout' ? 'Stopped:' : 'Error:'}</strong>{' '}
            {props.error.message}
          </div>
        )}
        <div className="table-names">
          <span className="muted small">Tables (click to insert):</span>
          {props.tables.map((t) => (
            <details key={t.name} className="table-name">
              <summary>
                <button type="button" className="link mono" onClick={() => insert(t.name)}>
                  {t.name}
                </button>{' '}
                <span className={`data-label small ${t.version}`}>{t.version === 'cleaned' ? 'Cleaned data' : 'Original data'}</span>
              </summary>
              <div className="col-list">
                {t.columns.map((c) => (
                  <button key={c.name} type="button" className="link mono small" onClick={() => insert(c.name)} title={c.type}>
                    {c.name} <span className="muted">{c.type.toLowerCase()}</span>
                  </button>
                ))}
              </div>
            </details>
          ))}
        </div>
      </details>

      {props.history.length > 0 && (
        <section className="history">
          <h3>Results this session</h3>
          <ul>
            {[...props.history].reverse().map((q) => (
              <li key={q.id}>
                <button type="button" className={`history-item ${props.shown === q.id ? 'selected' : ''}`} onClick={() => props.onShow(q)}>
                  <span className="mono small">{q.id}</span> <DataLabel q={q} />
                  <span className="mono small history-sql">{q.sql}</span>
                  <span className={`small ${q.truncated ? 'warn-text' : 'muted'}`}>{q.row_note}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- results (right)

export function QueryTableView({ q }: { q: QueryRecord }): React.JSX.Element {
  const numeric = q.types.map(isNumericType)
  return (
    <div className="preview-wrap">
      <div className="pad">
        <ResultHead q={q} />
      </div>
      <div className="preview-scroll" tabIndex={0} aria-label="Query result">
        <table className="grid preview">
          <thead>
            <tr>
              <th className="num rownum">#</th>
              {q.columns.map((c, i) => (
                <th key={i} className={`mono ${numeric[i] ? 'num' : ''}`} title={q.types[i]}>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {q.rows.map((r, i) => (
              <tr key={i}>
                <td className="num rownum">{i + 1}</td>
                {r.map((v, k) => (
                  <td key={k} className={`mono ${numeric[k] ? 'num' : ''}`}>
                    {v === null ? <Cell value={null} /> : typeof v === 'string' ? <Cell value={v} /> : String(v)}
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

export function QuerySqlView({ q }: { q: QueryRecord }): React.JSX.Element {
  return (
    <div className="view sql-view">
      <ResultHead q={q} />
      <h4>You wrote</h4>
      <pre className="sql-block">{q.sql}</pre>
      <h4>Run as (after the checks)</h4>
      <pre className="sql-block">{q.executed_sql}</pre>
      <h4>Tables used</h4>
      <ul className="small">
        {q.tables.map((t) => (
          <li key={t.name}>
            <span className="mono">{t.name}</span> = {t.display_name}:{' '}
            <b>{t.version === 'cleaned' ? `cleaned data (${t.cleaned_steps} saved cleaning step${t.cleaned_steps === 1 ? '' : 's'})` : 'original data'}</b>
          </li>
        ))}
      </ul>
      <p className="muted small">Ran {q.created.replace('T', ' ')}.</p>
    </div>
  )
}

export function QueryChartView({ q }: { q: QueryRecord }): React.JSX.Element {
  const el = useRef<HTMLDivElement>(null)
  const [kind, setKind] = useState<'bar' | 'line'>(() => (/DATE|TIME/.test(q.types[0] ?? '') ? 'line' : 'bar'))
  const ys = q.types.map((t, i) => (i > 0 && isNumericType(t) ? i : -1)).filter((i) => i > 0).slice(0, MAX_SERIES)
  const rows = q.rows.slice(0, CHART_POINTS)
  const cut = q.truncated || q.rows.length > CHART_POINTS
  useEffect(() => {
    if (!el.current || !ys.length) return
    const chart = echarts.init(el.current, undefined, { renderer: 'canvas' })
    chart.setOption({
      animation: false,
      // Tooltips drawn on the canvas: no HTML with inline styles, so the strict CSP stays as it is.
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      legend: { top: 0, type: 'scroll' },
      grid: { left: 8, right: 16, top: 32, bottom: 8, containLabel: true },
      xAxis: { type: 'category', data: rows.map((r) => (r[0] === null ? '(empty)' : String(r[0]))) },
      yAxis: { type: 'value' },
      series: ys.map((i) => ({ name: q.columns[i], type: kind, data: rows.map((r) => r[i]), showSymbol: rows.length <= 60 }))
    })
    const resize = new ResizeObserver(() => chart.resize())
    resize.observe(el.current)
    return () => {
      resize.disconnect()
      chart.dispose()
    }
  }, [q, kind, ys.join(',')]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="view chart-view">
      <ResultHead q={q} />
      {ys.length === 0 ? (
        <p className="muted">No number column to chart. The chart uses the first column as labels and the number columns as values.</p>
      ) : (
        <>
          <div className="row-actions">
            <span className="small muted">
              {q.columns[0]} by {ys.map((i) => q.columns[i]).join(', ')}
            </span>
            <span className="seg">
              {(['bar', 'line'] as const).map((k) => (
                <button key={k} type="button" className={`btn small ${kind === k ? '' : 'secondary'}`} onClick={() => setKind(k)}>
                  {k === 'bar' ? 'Bars' : 'Line'}
                </button>
              ))}
            </span>
          </div>
          {cut && (
            <p className="small warn-text" data-testid="chart-cut">
              The chart shows only the first {fmt(rows.length)} rows, not the full result.
            </p>
          )}
          <div ref={el} className="chart-box" data-testid="chart" />
        </>
      )}
    </div>
  )
}
