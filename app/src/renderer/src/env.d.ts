import type { TraceTaleApi } from '../../preload'

declare global {
  interface Window {
    tracetale: TraceTaleApi
  }
}

export {}
