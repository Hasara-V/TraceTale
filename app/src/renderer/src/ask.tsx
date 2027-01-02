// The split screen: questions and the read-only "Advanced: Run SQL" box in the middle,
// the result (table, chart, SQL) on the right. Every result says which data it used and which question
// it answers. Each number in a summary can be clicked to see its SQL, its result row and any formula.

import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TitleComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef, useState } from 'react'
import { AskRecord, call, fmt, isNumericType, Job, LeftOut, Meaning, plural, QueryRecord, QueryTable, showValue, Summary, Trace } from './api'
import { Cell } from './components'

echarts.use([BarChart, LineChart, GridComponent, LegendComponent, TitleComponent, TooltipComponent, CanvasRenderer])

/** The text shown for one cell: period labels for the time column, separators for amounts only. */
function cellText(q: QueryRecord, row: number, col: number): string {
  if (col === 0 && q.axis) return q.axis.labels[row]
  return showValue(q.rows[row][col], q.column_kinds?.[col])
}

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

/** Which question a result answers, or that it came from the SQL box. Shown above every result. */
export function ResultQuestion({ question }: { question?: string }): React.JSX.Element {
  return (
    <p className="result-question small" data-testid="result-question">
      {question ? (
        <>
          Question: <b>{question}</b>
        </>
      ) : (
        <>Your SQL query (Advanced: Run SQL)</>
      )}
    </p>
  )
}

function ResultHead({ q, question }: { q: QueryRecord; question?: string }): React.JSX.Element {
  return (
    <div className="result-head">
      <ResultQuestion question={question} />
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

type Problem = { kind: string; message: string }
export type AskFn = (question: string, clarifications?: Meaning[], remember?: boolean) => void

/** Exactly what TraceTale sends to Gemini about the data, loaded when opened. */
function SentToGemini(): React.JSX.Element {
  const [card, setCard] = useState<unknown>()
  const [error, setError] = useState<string>()
  return (
    <details
      className="sent"
      onToggle={(e) => {
        if ((e.target as HTMLDetailsElement).open && card === undefined)
          call<{ card: unknown }>('askContext')
            .then((r) => setCard(r.card))
            .catch((err: Error) => setError(err.message))
      }}
    >
      <summary className="small">What TraceTale sends to Gemini</summary>
      <p className="muted small">
        Table and column names, types, row counts, missing and distinct counts, minimum and maximum of numbers and dates,
        how tables join, and up to 10 common values of short category columns. Never free text, IDs or rows. Your
        question is sent too. The free Gemini tier may use what it is sent.
      </p>
      {error && <p className="query-error small">{error}</p>}
      {card !== undefined && (
        <pre className="sql-block sent-json" data-testid="sent-card">
          {JSON.stringify(card, null, 1)}
        </pre>
      )}
    </details>
  )
}

function LeftOutRow({ lo }: { lo: LeftOut }): React.JSX.Element {
  const where = `${lo.table}${lo.joined_with.length ? ` joined with ${lo.joined_with.join(', ')}` : ''}`
  const counted =
    lo.rows_left_out === null || lo.rows_total === null
      ? lo.kind === 'having'
        ? 'This condition drops whole groups; TraceTale could not count them.'
        : 'TraceTale could not count these rows.'
      : lo.kind === 'join'
        ? `${plural(lo.rows_left_out, 'row')} of ${fmt(lo.rows_total)} in ${lo.table} find no match in ${lo.joined_with.join(', ')} and drop out (counted by TraceTale, before the filters).` +
          (lo.harmless ? ' They cannot change the answer, because it only uses values from the other side, so no approval is needed.' : '')
        : `${plural(lo.rows_left_out, 'row')} of ${fmt(lo.rows_total)} ${lo.after_filters ? 'rows kept by the filters' : 'rows'} in ${where} left out (counted by TraceTale).`
  return (
    <li className={lo.explained ? '' : 'unexplained'}>
      {lo.description} <span className="mono small">{lo.condition}</span>
      <div className="small muted">
        {lo.explained ? counted : 'The plan did not list this condition, so it needs your approval.'}
      </div>
    </li>
  )
}

function PlanList({ items, render }: { items: unknown[]; render: () => React.ReactNode }): React.JSX.Element {
  return items.length ? <ul>{render()}</ul> : <>None</>
}

/** The meanings of unclear words this answer uses, each with a way to change it. */
function Meanings(props: { a: AskRecord; running: boolean; onChange: (family: string) => void }): React.JSX.Element | null {
  const used = props.a.meanings.filter((m) => m.family)
  const other = (props.a.clarification ?? []).filter((m) => !m.family)
  if (!used.length && !other.length) return null
  return (
    <ul className="meanings small" data-testid="meanings">
      {used.map((m) => (
        <li key={m.family}>
          &ldquo;{m.word ?? m.family}&rdquo; means: <b>{m.answer}</b>
          {m.saved ? ' (your choice for this workspace)' : ''}{' '}
          <button type="button" className="link small" disabled={props.running} onClick={() => props.onChange(m.family!)}>
            Change
          </button>
        </li>
      ))}
      {other.map((m) => (
        <li key={m.question}>
          You answered &ldquo;{m.question}&rdquo; with <b>{m.answer}</b>.
        </li>
      ))}
    </ul>
  )
}

/** One number's trace: its SQL, the exact result row, and the formula and inputs when code worked it out. */
function TraceBox({ t, text }: { t: Trace; text: string }): React.JSX.Element {
  const what = t.says ? `is the ${t.says}.` : t.written_by ? 'was written by TraceTale from its own counts.' : `comes from result ${t.query}.`
  return (
    <div className="trace small" data-testid="trace">
      <p>
        <b>{text}</b> {what}
      </p>
      {t.formula && (
        <p data-testid="trace-formula">
          Formula: <span className="mono">{t.formula}</span>
        </p>
      )}
      {t.inputs && t.inputs.length > 0 && <p>Inputs: {t.inputs.map((i) => `${i.label} = ${i.value}`).join('; ')}</p>}
      {t.columns && t.values && (
        <div className="trace-scroll">
          <table className="grid trace-row" data-testid="trace-row">
            <thead>
              <tr>
                <th className="num">Row</th>
                {t.columns.map((c) => (
                  <th key={c} className="mono">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="num">{(t.row ?? 0) + 1}</td>
                {t.values.map((v, i) => (
                  <td key={i} className="mono">
                    {v}
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </div>
      )}
      <p className="muted">SQL of result {t.query}:</p>
      <pre className="sql-block">{t.sql}</pre>
      {t.count_sql && t.count_sql.length > 0 && <p className="muted">Counted with:</p>}
      {t.count_sql?.map((c) => (
        <pre key={c} className="sql-block">
          {c}
        </pre>
      ))}
    </div>
  )
}

/** 4D: the summary, with every number filled in by code and clickable, and the notes TraceTale writes under it. */
function SummaryView({ s }: { s: Summary }): React.JSX.Element {
  // A clicked value is "s3" (segment 3) or "n1" (note 1).
  const [open, setOpen] = useState<string | null>(null)
  const shown = open?.startsWith('s') ? s.segments[Number(open.slice(1))] : open?.startsWith('n') ? s.notes[Number(open.slice(1))] : undefined
  const toggle = (id: string): void => setOpen(open === id ? null : id)
  const caught = [...s.problems, ...s.rewrite_problems]
  return (
    <div className={`summary ${s.by}`} data-testid="summary" data-by={s.by}>
      <h4>Summary</h4>
      <p className="summary-text" data-testid="summary-text">
        {s.segments.map((seg, i) =>
          seg.trace ? (
            <button
              key={i}
              type="button"
              className={`traced value ${open === `s${i}` ? 'open' : ''}`}
              title="Show where this comes from"
              onClick={() => toggle(`s${i}`)}
            >
              {seg.text}
            </button>
          ) : (
            <span key={i}>{seg.text}</span>
          )
        )}
      </p>
      <p className={`small summary-label ${s.by === 'code' ? 'warn-text' : 'muted'}`} data-testid="summary-label">
        {s.label} Click a number to see where it comes from.
      </p>
      {s.notes.length > 0 && (
        <div className="summary-notes" data-testid="summary-notes">
          <h5>Notes</h5>
          <ul className="small">
            {s.notes.map((n, i) => (
              <li key={n.key + i} data-note={n.key}>
                <button type="button" className={`traced note ${open === `n${i}` ? 'open' : ''}`} title="Show how TraceTale counted this" onClick={() => toggle(`n${i}`)}>
                  {n.text}
                </button>
              </li>
            ))}
          </ul>
          <p className="small muted">Written by TraceTale from its own counts, not by the AI.</p>
        </div>
      )}
      {shown?.trace && <TraceBox t={shown.trace} text={shown.text} />}
      {caught.length > 0 && (
        <details className="small">
          <summary>{s.by === 'code' ? 'Why the AI summary was not shown' : 'What the checker caught in the first AI summary'}</summary>
          <ul>
            {caught.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </details>
      )}
      <details className="small">
        <summary>Sent to Gemini for the summary</summary>
        {s.sent ? (
          <pre className="sql-block sent-json" data-testid="summary-sent">
            {JSON.stringify(s.sent, null, 1)}
          </pre>
        ) : (
          <p className="muted">Nothing: this result was not sent.</p>
        )}
      </details>
    </div>
  )
}

function AskCard(props: {
  a: AskRecord
  running: boolean
  onAsk: AskFn
  onApprove: (id: string) => void
  onChangeMeaning: (a: AskRecord, family: string) => void
}): React.JSX.Element {
  const { a } = props
  const [other, setOther] = useState('')
  const [keep, setKeep] = useState(true)
  const answer = (text: string): void => {
    const mine: Meaning = { question: a.clarify_question ?? '', answer: text }
    if (a.clarify_family) Object.assign(mine, { family: a.clarify_family, word: a.clarify_word ?? a.clarify_family })
    const earlier = (a.clarification ?? []).map(({ question, answer, family, word }) => ({ question, answer, family, word }))
    props.onAsk(a.question, [...earlier, mine], !!a.clarify_family && keep)
  }
  return (
    <section className="ask-card" data-testid="ask-card" data-status={a.status}>
      <h3 className="ask-q">{a.question}</h3>
      <Meanings a={a} running={props.running} onChange={(f) => props.onChangeMeaning(a, f)} />
      {a.status === 'clarify' && (
        <div className="clarify" data-testid="clarify">
          <p>
            <b>One question first:</b> {a.clarify_question}
            {a.clarify_family && <span className="small muted"> (asked by TraceTale, not the AI)</span>}
          </p>
          <div className="row-actions">
            {a.options.map((o) => (
              <button key={o} className="btn secondary" disabled={props.running} onClick={() => answer(o)}>
                {o}
              </button>
            ))}
          </div>
          <div className="row-actions ask-row">
            <input
              className="text-input"
              value={other}
              placeholder="Or type your answer"
              aria-label="Your answer"
              onChange={(e) => setOther(e.target.value)}
            />
            <button className="btn" disabled={!other.trim() || props.running} onClick={() => answer(other.trim())}>
              Answer
            </button>
          </div>
          {a.clarify_family && (
            <label className="small keep-meaning">
              <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} /> Use this meaning for every
              question in this workspace
            </label>
          )}
        </div>
      )}
      {a.status === 'cannot_answer' && (
        <p className="cannot" data-testid="cannot-answer">
          <b>The data cannot answer this question.</b> {a.reason}
        </p>
      )}
      {a.status === 'failed' && (
        <p className="query-error small" data-testid="ask-failed">
          {a.error}
        </p>
      )}
      {a.status === 'plan' && (
        <div className="plan" data-testid="plan">
          <h4>Plan</h4>
          <dl className="plan-list">
            <dt>Tables</dt>
            <dd className="mono">{a.tables.join(', ')}</dd>
            <dt>Measure</dt>
            <dd data-testid="measure">
              <b>{a.measure?.name}</b>: {a.measure?.definition}
            </dd>
            <dt>Grouped by</dt>
            <dd data-testid="grouping" title="Read from the SQL by TraceTale">
              {a.grouping.length ? a.grouping.join(', ') : 'Nothing: one total'}
            </dd>
            <dt>Filters</dt>
            <dd>
              <PlanList
                items={a.filters}
                render={() =>
                  a.filters.map((f) => (
                    <li key={f.condition + f.description}>
                      {f.description} <span className="mono small">{f.condition}</span>
                    </li>
                  ))
                }
              />
            </dd>
            <dt>Rows left out</dt>
            <dd data-testid="left-out">
              <PlanList items={a.left_out} render={() => a.left_out.map((lo) => <LeftOutRow key={lo.condition + lo.description} lo={lo} />)} />
            </dd>
            <dt>Assumptions</dt>
            <dd>
              <PlanList items={a.assumptions} render={() => a.assumptions.map((x) => <li key={x}>{x}</li>)} />
            </dd>
          </dl>
          {a.warnings.map((w) => (
            <div key={w} className="join-warning small" role="note">
              <strong>Warning:</strong> {w}
            </div>
          ))}
          <details className="plan-sql">
            <summary className="small">SQL (checked, read-only)</summary>
            <pre className="sql-block">{a.sql}</pre>
          </details>
          {a.needs_approval && !a.query && (
            <div className="ask-approve small" data-testid="ask-approve">
              <span>This plan leaves out rows. Nothing has run yet.</span>
              <button className="btn" disabled={props.running} onClick={() => props.onApprove(a.id)}>
                Approve and run
              </button>
            </div>
          )}
          {a.query && (
            <p className="small muted">
              Result <span className="mono">{a.query.id}</span> is in the Results panel
              {a.approved ? ', run after your approval' : ''}.
            </p>
          )}
          {a.summary && <SummaryView s={a.summary} />}
        </div>
      )}
      {a.attempts.length > 0 && (
        <details className="small">
          <summary>{a.attempts.length === 1 ? 'One AI reply' : `${a.attempts.length} AI replies`} did not pass the checks</summary>
          <ul>
            {a.attempts.map((t, i) => (
              <li key={i}>
                <span className="mono">{t.sql ?? '(no SQL)'}</span>: {t.error}
              </li>
            ))}
          </ul>
        </details>
      )}
      <details className="small">
        <summary>
          Sent to Gemini (
          {a.sent.length === 0
            ? 'nothing was sent'
            : a.calls === 0
              ? 'answer reused from the cache, no new call'
              : plural(a.calls, 'call')}
          {a.model ? `, model ${a.model}` : ''})
        </summary>
        {a.sent.map((text, i) => (
          <pre key={i} className="sql-block sent-json">
            {text}
          </pre>
        ))}
      </details>
    </section>
  )
}

export function AskView(props: {
  tables: QueryTable[]
  history: QueryRecord[]
  job?: Job
  error?: Problem
  asks: AskRecord[]
  shownAsk?: AskRecord
  askJob?: Job
  askError?: Problem
  onAsk: AskFn
  onApprove: (id: string) => void
  onChangeMeaning: (a: AskRecord, family: string) => void
  onShowAsk: (a: AskRecord) => void
  onRun: (sql: string) => void
  onShow: (q: QueryRecord) => void
  shown?: string
}): React.JSX.Element {
  const [sql, setSql] = useState('')
  const [question, setQuestion] = useState('')
  const box = useRef<HTMLTextAreaElement>(null)
  const running = props.job?.state === 'running'
  const asking = props.askJob?.state === 'running'
  const submit = (): void => {
    if (question.trim() && !asking) props.onAsk(question.trim())
  }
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
        <div className="row-actions ask-row">
          <input
            id="question"
            className="text-input"
            placeholder="How many orders were placed each month in 2017?"
            value={question}
            maxLength={1000}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submit()
            }}
          />
          <button className="btn" disabled={!question.trim() || asking} onClick={submit}>
            {asking ? 'Thinking…' : 'Ask'}
          </button>
        </div>
        <p className="muted small">
          The AI writes a plan and one read-only SELECT; TraceTale checks and runs it. Then the AI writes a short summary
          in which TraceTale fills in and checks every number.
        </p>
        <SentToGemini />
        {props.askError && (
          <div className="query-error small" role="alert" data-testid="ask-error">
            <strong>{props.askError.kind === 'ai' ? 'AI:' : props.askError.kind === 'blocked' ? 'Blocked:' : 'Error:'}</strong>{' '}
            {props.askError.message}
          </div>
        )}
        {props.shownAsk && (
          <AskCard
            key={props.shownAsk.id}
            a={props.shownAsk}
            running={asking}
            onAsk={props.onAsk}
            onApprove={props.onApprove}
            onChangeMeaning={props.onChangeMeaning}
          />
        )}
        {props.asks.length > 1 && (
          <div className="ask-history">
            <span className="muted small">Questions this session:</span>
            {[...props.asks].reverse().map((a) => (
              <button
                key={a.id}
                type="button"
                className={`link small ${props.shownAsk?.id === a.id ? 'selected' : ''}`}
                onClick={() => props.onShowAsk(a)}
              >
                {a.question}
              </button>
            ))}
          </div>
        )}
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

/** The Results panel for a question that has no result yet: never another question's result. */
export function NoResultYet({ a }: { a: AskRecord }): React.JSX.Element {
  const why =
    a.status === 'clarify'
      ? 'TraceTale needs your answer to a question first.'
      : a.status === 'cannot_answer'
        ? 'The data cannot answer this question.'
        : a.status === 'failed'
          ? 'This question failed, so there is no result.'
          : 'This plan is waiting for your approval. Nothing has run yet.'
  return (
    <div className="view no-result" data-testid="no-result">
      <ResultQuestion question={a.question} />
      <p className="muted">No result yet. {why}</p>
    </div>
  )
}

export function QueryTableView({ q, question }: { q: QueryRecord; question?: string }): React.JSX.Element {
  const numeric = q.types.map(isNumericType)
  return (
    <div className="preview-wrap">
      <div className="pad">
        <ResultHead q={q} question={question} />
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
                  <td key={k} className={`mono ${numeric[k] ? 'num' : ''}`} title={v === null ? undefined : String(v)}>
                    {v === null ? <Cell value={null} /> : typeof v === 'string' && !(k === 0 && q.axis) ? <Cell value={v} /> : cellText(q, i, k)}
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

export function QuerySqlView({ q, question }: { q: QueryRecord; question?: string }): React.JSX.Element {
  return (
    <div className="view sql-view">
      <ResultHead q={q} question={question} />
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

export function QueryChartView({ q, question }: { q: QueryRecord; question?: string }): React.JSX.Element {
  const el = useRef<HTMLDivElement>(null)
  const [kind, setKind] = useState<'bar' | 'line'>(() => (/DATE|TIME/.test(q.types[0] ?? '') ? 'line' : 'bar'))
  const ys = q.types.map((t, i) => (i > 0 && isNumericType(t) ? i : -1)).filter((i) => i > 0).slice(0, MAX_SERIES)
  const axis = q.axis
  // Every period from the first to the last; a period with no row is a gap (null), never a zero.
  const points: (number | null)[] = axis?.periods ? axis.periods.map((p) => p.row) : q.rows.map((_, i) => i)
  const shown = points.slice(0, CHART_POINTS)
  const cut = q.truncated || points.length > CHART_POINTS
  const incomplete = new Set(axis?.incomplete ?? [])
  useEffect(() => {
    if (!el.current || !ys.length) return
    const chart = echarts.init(el.current, undefined, { renderer: 'canvas' })
    const labels = shown.map((r, k) =>
      axis?.periods ? axis.periods[k].label : r === null ? '' : q.rows[r][0] === null ? '(empty)' : cellText(q, r, 0)
    )
    // One kind for the value axis: shares as %, money with two decimals, counts with separators.
    const yKind = q.column_kinds?.[ys[0]] ?? 'number'
    const fmtNum = (v: unknown): string => (typeof v === 'number' ? showValue(v, yKind) : '–')
    chart.setOption({
      animation: false,
      // Tooltips drawn on the canvas: no HTML with inline styles, so the strict CSP stays as it is.
      tooltip: { trigger: 'axis', renderMode: 'richText', valueFormatter: fmtNum },
      legend: { top: 0, type: 'scroll' },
      grid: { left: 8, right: 16, top: 32, bottom: 8, containLabel: true },
      // Periods that may be incomplete are marked with * on the axis and drawn faded.
      xAxis: { type: 'category', data: labels.map((l) => (incomplete.has(l) ? `${l}*` : l)) },
      yAxis: { type: 'value', axisLabel: { formatter: (v: number) => showValue(v, yKind === 'money' ? 'number' : yKind) } },
      series: ys.map((i) => ({
        name: q.columns[i],
        type: kind,
        connectNulls: false,
        showSymbol: shown.length <= 60,
        data: shown.map((r, k) => {
          const value = r === null ? null : q.rows[r][i]
          return incomplete.has(labels[k]) ? { value, itemStyle: { opacity: 0.35 } } : value
        })
      }))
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
      <ResultHead q={q} question={question} />
      {ys.length === 0 ? (
        <p className="muted">No number column to chart. The chart uses the first column as labels and the number columns as values.</p>
      ) : (
        <>
          <div className="row-actions">
            <span className="small muted chart-title" data-testid="chart-title">
              {ys.map((i) => q.columns[i]).join(', ')} by {q.columns[0]}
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
              The chart shows only the first {fmt(shown.length)} {axis?.periods ? 'periods' : 'rows'}, not the full result.
            </p>
          )}
          {axis?.notes.map((n) => (
            <p key={n} className="small chart-note" data-testid="chart-note">
              {incomplete.size > 0 && n.includes('may be incomplete') ? `* ${n}` : n}
            </p>
          ))}
          <div ref={el} className="chart-box" data-testid="chart" />
        </>
      )}
    </div>
  )
}
