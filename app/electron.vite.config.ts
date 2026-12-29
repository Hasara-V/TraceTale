import react from '@vitejs/plugin-react'
import { defineConfig } from 'electron-vite'
import type { Plugin } from 'vite'
import { buildCsp } from './src/main/csp'

// Inserts the CSP from src/main/csp.ts into index.html, so it is defined in one place.
function cspMeta(dev: boolean): Plugin {
  return {
    name: 'tracetale-csp',
    transformIndexHtml: (html) =>
      html.replace(
        '<meta charset="UTF-8" />',
        `<meta charset="UTF-8" />\n    <meta http-equiv="Content-Security-Policy" content="${buildCsp(dev)}" />`
      )
  }
}

export default defineConfig(({ command }) => ({
  main: {},
  preload: {},
  renderer: {
    plugins: [react(), cspMeta(command === 'serve')]
  }
}))
