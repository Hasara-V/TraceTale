// Content Security Policy for the app window. This is the ONLY place it is defined;
// electron.vite.config.ts injects it into index.html as a <meta> tag.
//
// The window talks to the engine only through the preload bridge, so the page
// itself needs no network access: connect-src is 'none'.
//
// The Pyodide sandbox runs in its own hidden window with SANDBOX_CSP below,
// so this main-window policy did not need any change for it.
// Stage 4, ECharts: nothing expected if charts render to canvas/SVG from bundled code.

const production: Record<string, string[]> = {
  'default-src': ["'self'"],
  'script-src': ["'self'"],
  'style-src': ["'self'"],
  'img-src': ["'self'", 'data:'],
  'font-src': ["'self'"],
  'connect-src': ["'none'"],
  'object-src': ["'none'"],
  'base-uri': ["'none'"],
  'form-action': ["'none'"],
  'frame-src': ["'none'"]
  // frame-ancestors is not listed: browsers ignore it in a <meta> tag, and an
  // Electron window cannot be embedded by other sites anyway.
}

// Development only: Vite's dev server injects inline scripts/styles for hot reload
// and uses a WebSocket. None of this is present in the built app.
const developmentExtras: Record<string, string[]> = {
  'script-src': ["'unsafe-inline'"],
  'style-src': ["'unsafe-inline'"],
  'connect-src': ['ws://localhost:*', 'http://localhost:*']
}

export function buildCsp(dev: boolean): string {
  return Object.entries(production)
    .map(([directive, sources]) => {
      let values = sources
      if (dev && developmentExtras[directive]) {
        values = [...sources.filter((s) => s !== "'none'"), ...developmentExtras[directive]]
      }
      return `${directive} ${values.join(' ')}`
    })
    .join('; ')
}

// Policy for the hidden sandbox window AND its worker. The tt-sandbox: protocol
// handler sends it as a header on every response, because a worker does not
// inherit the page's policy; it takes the policy of its own script response.
//   script-src 'wasm-unsafe-eval'  lets WebAssembly (Pyodide) compile; JavaScript eval stays blocked.
//   connect-src tt-sandbox:        lets Pyodide load its own bundled files; that protocol serves nothing else.
//   No http:, https:, ws: or file: anywhere, so Python code cannot reach the internet, the engine or PC files.
export const SANDBOX_CSP = [
  "default-src 'none'",
  "script-src tt-sandbox: 'wasm-unsafe-eval'",
  'worker-src tt-sandbox:',
  'connect-src tt-sandbox:',
  "base-uri 'none'",
  "form-action 'none'"
].join('; ')
