import { useCallback, useEffect, useMemo, useState } from 'react'
import type { EngineStatus } from '../../preload'
import { call, Job, JoinSuggestion, Preview, TableInfo, TableProfile, waitForJob } from './api'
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

type Tab = 'overview' | 'profile' | 'joins'

const STATUS_LABELS: Record<EngineStatus['state'], string> = {
  starting: 'Starting…',
  connected: 'Engine connected',
  stopped: 'Engine stopped'
}

const clamp = (v: number, lo: number, hi: number): number => Math.min(hi, Math.max(lo, v))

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
  const [jobs, setJobs] = useState<Record<string, Job>>({})
  const [messages, setMessages] = useState<string[]>([])
  const [testing, setTesting] = useState(false)
  const [aiResult, setAiResult] = useState<TestResult | null>(null)
  const [leftW, setLeftW] = useState(260)
  const [rightW, setRightW] = useState(420)

  const connected = status.state === 'connected'
  const track = useCallback((j: Job) => setJobs((all) => ({ ...all, [j.id]: j })), [])
  const names = useMemo(() => new Map(tables.map((t) => [t.id, t.display_name])), [tables])
  const current = tables.find((t) => t.id === selected)

  useEffect(() => {
    const off = window.tracetale.onEngineStatus(setStatus)
    void window.tracetale.engineStatus().then((s) => s && setStatus(s))
    return off
  }, [])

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
        if (done.state === 'done' && done.result) setProfiles((p) => ({ ...p, [id]: done.result! }))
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
      style={{ gridTemplateColumns: `${leftW}px 6px minmax(360px, 1fr) 6px ${rightW}px` }}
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
      <Splitter label="Resize files panel" onResize={(dx) => setLeftW((w) => clamp(w + dx, 200, 420))} />

      <main className="panel work" aria-label="Work area">
        <div className="tabs" role="tablist">
          {(['overview', 'profile', 'joins'] as Tab[]).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? 'active' : ''}`} onClick={() => setTab(t)}>
              {{ overview: 'Overview', profile: 'Profile', joins: 'Joins' }[t]}
            </button>
          ))}
          {current && <span className="tab-context muted small">{current.display_name}</span>}
        </div>
        {!current && tab !== 'joins' ? (
          <div className="view center empty-state">
            <h2>Start by adding data</h2>
            <p className="muted">Drop CSV, Excel, Parquet or SQLite files on the left, or use “Add files…”.</p>
          </div>
        ) : tab === 'overview' && current ? (
          <Overview table={current} profile={profiles[current.id]} />
        ) : tab === 'profile' && current ? (
          <ProfileView profile={profiles[current.id]} job={profileJobs[current.id]} onRun={() => void profileTable(current.id)} />
        ) : (
          <JoinsView joins={joins} names={names} job={joinJob} tableCount={tables.length} onRun={() => void runJoins()} />
        )}
      </main>
      <Splitter label="Resize results panel" onResize={(dx) => setRightW((w) => clamp(w - dx, 300, 720))} />

      <aside className="panel results" aria-label="Results">
        <div className="panel-head">
          <h2>Results</h2>
        </div>
        <JobList jobs={running} onStop={stop} />
        <PreviewTable preview={selected ? previews[selected] : undefined} />
      </aside>
    </div>
  )
}
