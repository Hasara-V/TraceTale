// The only engine calls the window may ask for. The renderer sends a name;
// the main process maps it to a method and path and adds the token.

export interface EngineRoute {
  method: 'GET' | 'POST'
  path: string
  timeoutMs: number
}

export const ENGINE_ROUTES = {
  health: { method: 'GET', path: '/health', timeoutMs: 5_000 },
  // Up to 3 rate-limit retries of about 30 s each, plus the call itself.
  llmTest: { method: 'POST', path: '/llm/test', timeoutMs: 150_000 }
} as const satisfies Record<string, EngineRoute>

export type EngineRouteName = keyof typeof ENGINE_ROUTES

export function resolveRoute(name: unknown): EngineRoute | null {
  if (typeof name !== 'string' || !Object.hasOwn(ENGINE_ROUTES, name)) return null
  return ENGINE_ROUTES[name as EngineRouteName]
}

export function authHeaders(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` }
}
