import { useEffect, useState } from 'react'
import type { EngineStatus } from '../../preload'

interface TestResult {
  ok: boolean
  message: string
  model?: string
  reply?: string
}

const LABELS: Record<EngineStatus['state'], string> = {
  starting: 'Starting…',
  connected: 'Engine connected',
  stopped: 'Engine stopped'
}

export default function App(): React.JSX.Element {
  const [status, setStatus] = useState<EngineStatus>({ state: 'starting', message: 'Starting engine…' })
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<TestResult | null>(null)

  useEffect(() => {
    const off = window.tracetale.onEngineStatus(setStatus)
    void window.tracetale.engineStatus().then((s) => s && setStatus(s))
    return off
  }, [])

  async function testAi(): Promise<void> {
    setTesting(true)
    setResult(null)
    try {
      setResult((await window.tracetale.engineRequest('llmTest')) as TestResult)
    } finally {
      setTesting(false)
    }
  }

  const connected = status.state === 'connected'

  return (
    <main className="shell">
      <header className="top">
        <h1>TraceTale</h1>
        <span className={`badge badge-${status.state}`} role="status" data-testid="engine-status">
          <span className="dot" aria-hidden="true" />
          {LABELS[status.state]}
        </span>
      </header>

      <section className="card">
        <h2>AI connection</h2>
        <p className="muted">
          Sends one short test message to the AI model. It skips the answer cache, so it is always a real call.
        </p>
        <button type="button" onClick={testAi} disabled={!connected || testing}>
          {testing ? 'Testing…' : 'Test AI connection'}
        </button>
        {result && (
          <div className={`result ${result.ok ? 'result-ok' : 'result-error'}`} data-testid="ai-result">
            <strong>{result.ok ? 'Connected' : 'Not connected'}</strong>
            <span>{result.message}</span>
            {result.ok && result.model && (
              <span className="muted">
                Model {result.model} replied: “{result.reply}”
              </span>
            )}
          </div>
        )}
        {status.state === 'stopped' && <p className="error-text">{status.message}</p>}
      </section>
    </main>
  )
}
