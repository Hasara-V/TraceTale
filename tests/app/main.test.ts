import { describe, expect, it } from 'vitest'
import { buildCsp } from '../../app/src/main/csp'
import { engineCommand } from '../../app/src/main/engine'
import { authHeaders, resolveRoute } from '../../app/src/main/routes'

describe('engine routes allow-list', () => {
  it('maps known names', () => {
    expect(resolveRoute('health')).toMatchObject({ method: 'GET', path: '/health' })
    expect(resolveRoute('llmTest')).toMatchObject({ method: 'POST', path: '/llm/test' })
  })

  it('refuses anything else, including shutdown and prototype keys', () => {
    for (const name of ['shutdown', '/health', 'toString', '__proto__', 'constructor', 42, null, undefined, {}]) {
      expect(resolveRoute(name)).toBeNull()
    }
  })

  it('sends the token as a bearer header', () => {
    expect(authHeaders('abc')).toEqual({ Authorization: 'Bearer abc' })
  })
})

describe('content security policy', () => {
  const prod = buildCsp(false)

  it('blocks network, plugins and inline code in the built app', () => {
    expect(prod).toContain("connect-src 'none'")
    expect(prod).toContain("script-src 'self';")
    expect(prod).toContain("object-src 'none'")
    expect(prod).toContain("frame-src 'none'")
    expect(prod).not.toContain('unsafe-inline')
    expect(prod).not.toContain('unsafe-eval')
    expect(prod).not.toContain('localhost')
  })

  it('only the dev build allows the Vite dev server', () => {
    const dev = buildCsp(true)
    expect(dev).toContain('ws://localhost:*')
    expect(dev).not.toContain("connect-src 'none'")
  })
})

describe('engine command', () => {
  it('uses the bundled exe when packaged, with paths that contain spaces', () => {
    const c = engineCommand(true, 'C:\\x', 'C:\\Program Files\\TraceTale\\resources')
    expect(c.command).toBe('C:\\Program Files\\TraceTale\\resources\\engine\\tracetale-engine.exe')
    expect(c.args).toEqual(['--parent-pid', String(process.pid)])
  })

  it('uses the venv python in development', () => {
    const c = engineCommand(false, 'D:\\Projects\\Data Science AI Agent\\tracetale\\app', '')
    expect(c.command).toBe('D:\\Projects\\Data Science AI Agent\\tracetale\\.venv\\Scripts\\python.exe')
    expect(c.args.slice(0, 2)).toEqual(['-m', 'engine.main'])
    expect(c.cwd).toBe('D:\\Projects\\Data Science AI Agent\\tracetale')
  })

  it('never puts a token on the command line', () => {
    const c = engineCommand(true, '', 'R')
    expect(c.args.join(' ')).not.toMatch(/token/i)
  })
})
