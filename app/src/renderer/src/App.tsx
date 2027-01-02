import { useCallback, useEffect, useMemo, useState } from 'react'
import type { EngineStatus } from '../../preload'
import {
  call,
  CleanResult,
  Explanation,
  Job,
  JoinSuggestion,
  AskOutcome,
  AskRecord,
  Meaning,
  Preview,
  QueryOutcome,
  QueryRecord,
  QueryTable,
  SaveResult,
  TableInfo,
  TableProfile,
  waitForJob
} from './api'
import { AskView, NoResultYet, QueryChartView, QuerySqlView, QueryTableView } from './ask'
import { ExplainView } from './explain'
import { FilePanel, JobList, JoinsView, Overview, PreviewTable, ProfileView, Splitter } from './components'

interface TestResult {
  ok: boolean
  message: string
  model?: string
  reply?: string
}

interface LoadResult {
  tables: TableInfo[]
  errors: string[]
}

type Tab = 'overview' | 'profile' | 'joins' | 'ask' | 'explain'
type ResultTab = 'preview' | 'table' | 'chart' | 'sql'
const RESULT_TABS: [ResultTab, string][] = [
  ['preview', 'Preview'],
  ['table', 'Table'],
  ['chart', 'Chart'],
  ['sql', 'SQL']
]

const STATUS_LABELS: Record<EngineStatus['state'], string> = {
  starting: 'Starting…',
  connected: 'Engine connected',
  stopped: 'Engine stopped'
}

const clamp = (v: number, lo: number, hi: number): number => Math.min(hi, Math.max(lo, v))

/** The engine decides: "Likely error" fixes start ticked, except fixes that remove a value; "Worth checking" never. */
const defaultTicks = (p: TableProfile): Record<string, boolean> =>
  Object.fromEntries(p.issues.filter((i) => i.fix).map((i) => [i.id, i.default_on]))

const CENTER_MIN = 360
const SPLITTERS = 12

/** Side panels shrink first when the window is narrow, so the work area keeps at least CENTER_MIN pixels. */
function fitPanels(width: number, left: number, right: number): [number, number] {
  const l = Math.min(left, Math.max(200, width - CENTER_MIN - SPLITTERS - 300))
  const r = Math.min(right, Math.max(300, width - CENTER_MIN - SPLITTERS - l))
  return [l, r]
}

export default function App(): React.JSX.Element {
  const [status, setStatus] = useState<EngineStatus>({ state: 'starting', message: 'Starting engine…' })
  const [tables, setTables] = useState<TableInfo[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('overview')
  const [previews, setPreviews] = useState<Record<string, Preview>>({})
  const [profiles, setProfiles] = useState<Record<string, TableProfile>>({})
  const [profileJobs, setProfileJobs] = useState<Record<string, Job>>({})
  const [joins, setJoins] = useState<JoinSuggestion[] | undefined>()
  const [joinJob, setJoinJob] = useState<Job | undefined>()
  const [ticks, setTicks] = useState<Record<string, Record<string, boolean>>>({})
  const [cleanJobs, setCleanJobs] = useState<Record<string, Job>>({})
  const [cleanResults, setCleanResults] = useState<Record<string, CleanResult>>({})
  const [saved, setSaved] = useState<Record<string, SaveResult>>({})
  const [explanations, setExplanations] = useState<Record<string, Record<string, Explanation>>>({})
  const [explainJobs, setExplainJobs] = useState<Record<string, Job>>({})
  const [cleanBusy, setCleanBusy] = useState(false)
  const [queryTables, setQueryTables] = useState<QueryTable[]>([])
  const [queries, setQueries] = useState<QueryRecord[]>([])
  const [shownQuery, setShownQuery] = useState<QueryRecord | undefined>()
  const [queryJob, setQueryJob] = useState<Job | undefined>()
  const [queryError, setQueryError] = useState<{ kind: string; message: string } | undefined>()
  const [asks, setAsks] = useState<AskRecord[]>([])
  const [shownAsk, setShownAsk] = useState<string | undefined>()
  const [askJob, setAskJob] = useState<Job | undefined>()
  const [askError, setAskError] = useState<{ kind: string; message: string } | undefined>()
  const [resultFor, setResultFor] = useState<AskRecord | undefined>() // a question shown with no result yet
  const [resultTab, setResultTab] = useState<ResultTab>('preview')
  const [jobs, setJobs] = useState<Record<string, Job>>({})
  const [messages, setMessages] = useState<string[]>([])
  const [testing, setTesting] = useState(false)
  const [aiResult, setAiResult] = useState<TestResult | null>(null)
  const [leftW, setLeftW] = useState(260)
  const [rightW, setRightW] = useState(420)
  const [winW, setWinW] = useState(window.innerWidth)
  const [fitLeft, fitRight] = fitPanels(winW, leftW, rightW)

  const connected = status.state === 'connected'
  const track = useCallback((j: Job) => setJobs((all) => ({ ...all, [j.id]: j })), [])
  const names = useMemo(() => new Map(tables.map((t) => [t.id, t.display_name])), [tables])
  const current = tables.find((t) => t.id === selected)

  useEffect(() => {
    const onResize = (): void => setWinW(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  useEffect(() => {
    const off = window.tracetale.onEngineStatus(setStatus)
    void window.tracetale.engineStatus().then((s) => s && setStatus(s))
    return off
  }, [])

  // ---------------------------------------------------------------- queries

  // Table names, columns and versions for the SQL box. Refreshed when tables, versions or profiles change.
  const profileKeys = Object.keys(profiles).sort().join(',')
  const tableKey = tables.map((t) => `${t.id}:${t.cleaned}:${t.rows}`).join(',')
  useEffect(() => {
    if (!connected) return
    call<{ tables: QueryTable[] }>('queryTables')
      .then((r) => setQueryTables(r.tables))
      .catch(() => undefined)
  }, [connected, tableKey, profileKeys])

  function showResult(q: QueryRecord): void {
    setQueries((all) => (all.some((x) => x.id === q.id) ? all : [...all, q]))
    setShownQuery(q)
    setResultTab('table')
  }

  /** Show a question in the Results panel: its own result, or "no result yet". Never another question's result. */
  function showAskResult(rec: AskRecord): void {
    setShownAsk(rec.id)
    if (rec.query) {
      setResultFor(undefined)
      showResult(rec.query)
    } else {
      setShownQuery(undefined)
      setResultFor(rec)
      setResultTab('table')
    }
  }

  // 4C: a question (or the user's answer to a question back), or running a plan after approval.
  async function runAsk(start: () => Promise<{ job: Job<AskOutcome> }>): Promise<void> {
    setAskError(undefined)
    try {
      const { job } = await start()
      const done = await waitForJob(job, (j) => {
        track(j)
        setAskJob(j)
      })
      if (done.state === 'failed') setAskError({ kind: 'error', message: done.error ?? 'The question failed.' })
      if (done.state === 'cancelled') setAskError({ kind: 'timeout', message: 'Stopped.' })
      const out = done.result
      if (!out) return
      if (!out.ok) {
        setAskError({ kind: out.kind, message: out.message })
        return
      }
      const rec = out.ask
      setAsks((all) => [...all.filter((a) => a.id !== rec.id), rec])
      showAskResult(rec)
    } catch (err) {
      setAskError({ kind: 'error', message: (err as Error).message })
    }
  }

  const ask = (question: string, clarifications?: Meaning[], remember?: boolean): Promise<void> =>
    runAsk(() => call('ask', undefined, { question, clarifications, remember: !!remember }))
  const approveAsk = (id: string): Promise<void> => runAsk(() => call('askRun', { askId: id }))
  /** "Change" on a meaning: forget the kept choice and ask the question again, so TraceTale asks again. */
  async function changeMeaning(a: AskRecord, family: string): Promise<void> {
    await call('meaningForget', { family }).catch(() => undefined)
    const others = (a.clarification ?? []).filter((m) => m.family !== family)
    await ask(a.question, others.length ? others : undefined)
  }
  // The question each result answers, shown above it.
  const questionOf = (q: QueryRecord): string | undefined => asks.find((a) => a.query?.id === q.id)?.question

  async function runQuery(sql: string): Promise<void> {
    setQueryError(undefined)
    try {
      const { job } = await call<{ job: Job<QueryOutcome> }>('query', undefined, { sql })
      const done = await waitForJob(job, (j) => {
        track(j)
        setQueryJob(j)
      })
      if (done.state === 'failed') setQueryError({ kind: 'error', message: done.error ?? 'The query failed.' })
      if (done.state === 'cancelled') setQueryError({ kind: 'timeout', message: 'The query was stopped.' })
      const out = done.result
      if (!out) return
      if (!out.ok) {
        setQueryError({ kind: out.kind, message: out.message })
        return
      }
      setQueries((all) => [...all, out.query])
      setResultFor(undefined)
      setShownQuery(out.query)
      setResultTab('table')
    } catch (err) {
      setQueryError({ kind: 'error', message: (err as Error).message })
    }
  }

  const refreshTables = useCallback(async () => {
    const res = await call<{ tables: TableInfo[] }>('workspace')
    setTables(res.tables)
    return res.tables
  }, [])

  const profileTable = useCallback(
    async (id: string) => {
      try {
        const { job } = await call<{ job: Job<TableProfile> }>('tableProfile', { tableId: id })
        const done = await waitForJob(job, (j) => {
          track(j)
          setProfileJobs((p) => ({ ...p, [id]: j }))
        })
        if (done.state === 'done' && done.result) {
          const prof = done.result
          setProfiles((p) => ({ ...p, [id]: prof }))
          setTicks((t) => ({ ...t, [id]: defaultTicks(prof) }))
          setExplanations((e) => ({ ...e, [id]: {} }))
        }
      } catch (err) {
        setMessages((m) => [...m, (err as Error).message])
      }
    },
    [track]
  )

  const runJoins = useCallback(async () => {
    try {
      const { job } = await call<{ job: Job<{ joins: JoinSuggestion[] }> }>('joins')
      const done = await waitForJob(job, (j) => {
        track(j)
        setJoinJob(j)
      })
      if (done.state === 'done' && done.result) setJoins(done.result.joins)
    } catch (err) {
      setMessages((m) => [...m, (err as Error).message])
    }
  }, [track])

  const afterAdd = useCallback(
    async (res: unknown) => {
      const r = res as { ok: boolean; cancelled?: boolean; errors?: string[]; job?: Job<LoadResult> }
      if (r.cancelled) return
      // Refused files are reported straight away, before any loading starts.
      setMessages([...(r.errors ?? [])])
      if (!r.job) return
      const done = await waitForJob(r.job, track)
      const loadErrors = [...(done.result?.errors ?? [])]
      if (done.state === 'failed') loadErrors.push(done.error ?? 'Loading failed.')
      if (loadErrors.length) setMessages((m) => [...m, ...loadErrors])
      const all = await refreshTables()
      const added = done.result?.tables ?? []
      if (added.length) {
        setSelected(added[0].id)
        setJoins(undefined)
        for (const t of added) await profileTable(t.id)
        if (all.length >= 2) void runJoins()
      }
    },
    [profileTable, refreshTables, runJoins, track]
  )

  // Preview loads whenever a table is selected for the first time.
  useEffect(() => {
    if (!selected || previews[selected]) return
    call<Preview>('tablePreview', { tableId: selected })
      .then((p) => setPreviews((all) => ({ ...all, [selected]: p })))
      .catch((err) => setMessages([(err as Error).message]))
  }, [selected, previews])

  async function remove(id: string): Promise<void> {
    await call('tableRemove', { tableId: id }).catch((err) => setMessages([(err as Error).message]))
    const left = await refreshTables()
    if (selected === id) setSelected(left[0]?.id ?? null)
    setJoins(undefined)
  }

  // ---------------------------------------------------------------- cleaner

  const forget = <T,>(id: string) => (all: Record<string, T>) => {
    const rest = { ...all }
    delete rest[id]
    return rest
  }

  async function approve(id: string): Promise<void> {
    const chosen = Object.entries(ticks[id] ?? {})
      .filter(([, on]) => on)
      .map(([fid]) => fid)
    setCleanResults(forget(id))
    try {
      const { job } = await call<{ job: Job<CleanResult> }>('clean', { tableId: id }, { findings: chosen })
      const done = await waitForJob(job, (j) => {
        track(j)
        setCleanJobs((c) => ({ ...c, [id]: j }))
      })
      if (done.state === 'done' && done.result) setCleanResults((c) => ({ ...c, [id]: done.result! }))
    } catch (err) {
      setMessages((m) => [...m, (err as Error).message])
    }
  }

  /** After Save or Undo the table has changed: reload its preview and profile it again. */
  async function tableChanged(id: string): Promise<void> {
    setPreviews(forget(id))
    setProfiles(forget(id))
    setCleanResults(forget(id))
    setCleanJobs(forget(id))
    setJoins(undefined)
    const all = await refreshTables()
    await profileTable(id)
    if (all.length >= 2) void runJoins()
  }

  async function saveClean(id: string): Promise<void> {
    setCleanBusy(true)
    try {
      const res = (await window.tracetale.saveCleaned(id)) as SaveResult
      if (res.cancelled) return
      if (!res.ok) {
        setMessages((m) => [...m, res.message ?? 'The cleaned table could not be saved.'])
        return
      }
      setSaved((s) => ({ ...s, [id]: res }))
      await tableChanged(id)
    } finally {
      setCleanBusy(false)
    }
  }

  async function discardClean(id: string): Promise<void> {
    await call('cleanDiscard', { tableId: id }).catch((err) => setMessages([(err as Error).message]))
    setCleanResults(forget(id))
    setCleanJobs(forget(id))
  }

  async function undoClean(id: string): Promise<void> {
    setCleanBusy(true)
    try {
      await call('cleanUndo', { tableId: id })
      setSaved(forget(id))
      await tableChanged(id)
    } catch (err) {
      setMessages((m) => [...m, (err as Error).message])
    } finally {
      setCleanBusy(false)
    }
  }

  async function explain(id: string): Promise<void> {
    try {
      const { job } = await call<{ job: Job<{ explanations: Record<string, Explanation> }> }>('explain', { tableId: id })
      const done = await waitForJob(job, (j) => {
        track(j)
        setExplainJobs((e) => ({ ...e, [id]: j }))
      })
      if (done.state === 'done' && done.result) setExplanations((e) => ({ ...e, [id]: done.result!.explanations }))
    } catch (err) {
      setMessages((m) => [...m, (err as Error).message])
    }
  }

  async function stop(id: string): Promise<void> {
    await call('jobCancel', { jobId: id }).catch(() => undefined)
  }

  async function testAi(): Promise<void> {
    setTesting(true)
    setAiResult(null)
    try {
      setAiResult((await window.tracetale.engineRequest('llmTest')) as TestResult)
    } finally {
      setTesting(false)
    }
  }

  const running = Object.values(jobs).filter((j) => j.state === 'running')

  return (
    <div
      className="app"
      style={{ gridTemplateColumns: `${fitLeft}px 6px minmax(${CENTER_MIN}px, 1fr) 6px ${fitRight}px` }}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => e.preventDefault()}
    >
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden="true">
            T
          </span>
          <h1>TraceTale</h1>
          <span className="workspace-name">Workspace: Untitled</span>
        </div>
        <div className="top-actions">
          <button type="button" className="btn ghost small" onClick={testAi} disabled={!connected || testing}>
            {testing ? 'Testing AI…' : 'Test AI connection'}
          </button>
          <span className={`badge badge-${status.state}`} role="status" data-testid="engine-status">
            <span className="dot" aria-hidden="true" />
            {STATUS_LABELS[status.state]}
          </span>
        </div>
      </header>

      {(aiResult || status.state === 'stopped' || messages.length > 0) && (
        <div className="banners">
          {status.state === 'stopped' && <div className="banner error">{status.message}</div>}
          {aiResult && (
            <div className={`banner ${aiResult.ok ? 'ok' : 'error'}`} data-testid="ai-result">
              <strong>{aiResult.ok ? 'Connected' : 'Not connected'}</strong> {aiResult.message}
              {aiResult.ok && aiResult.model && (
                <span className="muted">
                  {' '}
                  Model {aiResult.model} replied: “{aiResult.reply}”
                </span>
              )}
              <button className="icon-btn" aria-label="Dismiss" onClick={() => setAiResult(null)}>
                ×
              </button>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className="banner error">
              {m}
              <button className="icon-btn" aria-label="Dismiss" onClick={() => setMessages((all) => all.filter((_, k) => k !== i))}>
                ×
              </button>
            </div>
          ))}
        </div>
      )}

      <FilePanel
        tables={tables}
        selected={selected}
        onSelect={setSelected}
        onRemove={remove}
        onPick={() => void window.tracetale.pickFiles().then(afterAdd)}
        onDrop={(files) => void window.tracetale.addDroppedFiles(files).then(afterAdd)}
        busy={!connected}
      />
      <Splitter label="Resize files panel" onResize={(dx) => setLeftW(clamp(fitLeft + dx, 200, 420))} />

      <main className="panel work" aria-label="Work area">
        <div className="tabs" role="tablist">
          {(['overview', 'profile', 'joins', 'ask', 'explain'] as Tab[]).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? 'active' : ''}`} onClick={() => setTab(t)}>
              {{ overview: 'Overview', profile: 'Profile', joins: 'Joins', ask: 'Ask', explain: 'Explain a change' }[t]}
            </button>
          ))}
          {current && <span className="tab-context muted small">{current.display_name}</span>}
        </div>
        {tab === 'ask' ? (
          <AskView
            tables={queryTables}
            history={queries}
            job={queryJob}
            error={queryError}
            asks={asks}
            shownAsk={asks.find((a) => a.id === shownAsk)}
            askJob={askJob}
            askError={askError}
            onAsk={(question, clarifications, remember) => void ask(question, clarifications, remember)}
            onApprove={(id) => void approveAsk(id)}
            onChangeMeaning={(a, family) => void changeMeaning(a, family)}
            onShowAsk={showAskResult}
            onRun={(sql) => void runQuery(sql)}
            onShow={(q) => {
              setResultFor(undefined)
              setShownQuery(q)
              setResultTab('table')
            }}
            shown={shownQuery?.id}
          />
        ) : tab === 'explain' ? (
          <ExplainView tablesKey={queryTables.map((t) => `${t.name}:${t.version}`).join(',')} />
        ) : !current && tab !== 'joins' ? (
          <div className="view center empty-state">
            <h2>Start by adding data</h2>
            <p className="muted">Drop CSV, Excel, Parquet or SQLite files on the left, or use “Add files…”.</p>
          </div>
        ) : tab === 'overview' && current ? (
          <Overview table={current} profile={profiles[current.id]} />
        ) : tab === 'profile' && current ? (
          <ProfileView
            profile={profiles[current.id]}
            job={profileJobs[current.id]}
            onRun={() => void profileTable(current.id)}
            table={current}
            ticks={ticks[current.id] ?? {}}
            onTick={(fid, on) => setTicks((t) => ({ ...t, [current.id]: { ...t[current.id], [fid]: on } }))}
            onApprove={() => void approve(current.id)}
            cleanJob={cleanJobs[current.id]}
            clean={cleanResults[current.id]}
            onSave={() => void saveClean(current.id)}
            onDiscard={() => void discardClean(current.id)}
            onUndo={() => void undoClean(current.id)}
            saved={saved[current.id]}
            busy={cleanBusy}
            explanations={explanations[current.id]}
            explainJob={explainJobs[current.id]}
            onExplain={() => void explain(current.id)}
          />
        ) : (
          <JoinsView joins={joins} names={names} job={joinJob} tableCount={tables.length} onRun={() => void runJoins()} />
        )}
      </main>
      <Splitter label="Resize results panel" onResize={(dx) => setRightW(clamp(fitRight - dx, 300, 720))} />

      <aside className="panel results" aria-label="Results">
        <div className="panel-head">
          <h2>Results</h2>
        </div>
        <div className="tabs result-tabs" role="tablist" aria-label="Result views">
          {RESULT_TABS.map(([t, label]) => (
            <button
              key={t}
              role="tab"
              aria-selected={resultTab === t}
              className={`tab ${resultTab === t ? 'active' : ''}`}
              onClick={() => setResultTab(t)}
              disabled={t !== 'preview' && !shownQuery && !resultFor}
            >
              {label}
            </button>
          ))}
        </div>
        <JobList jobs={running} onStop={stop} />
        {resultTab !== 'preview' && !shownQuery && resultFor ? (
          <NoResultYet a={resultFor} />
        ) : resultTab === 'preview' || !shownQuery ? (
          <PreviewTable preview={selected ? previews[selected] : undefined} cleaned={(current?.cleaned ?? 0) > 0} />
        ) : resultTab === 'table' ? (
          <QueryTableView q={shownQuery} question={questionOf(shownQuery)} />
        ) : resultTab === 'chart' ? (
          <QueryChartView q={shownQuery} question={questionOf(shownQuery)} />
        ) : (
          <QuerySqlView q={shownQuery} question={questionOf(shownQuery)} />
        )}
      </aside>
    </div>
  )
}
