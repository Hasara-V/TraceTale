import react from '@vitejs/plugin-react'
import { defineConfig } from 'electron-vite'
import { resolve } from 'node:path'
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
  preload: {
    build: {
      rollupOptions: {
        // index: the app window's bridge. sandbox: only hands a message port to the sandbox page.
        input: {
          index: resolve(__dirname, 'src/preload/index.ts'),
          sandbox: resolve(__dirname, 'src/preload/sandbox.ts')
        }
      }
    }
  },
  renderer: {
    plugins: [react(), cspMeta(command === 'serve')]
  }
}))
