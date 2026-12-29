// Maps tt-sandbox://app/... URLs to files in the sandbox folder. Pure, so it can be unit tested.

import path from 'node:path'

export const SANDBOX_SCHEME = 'tt-sandbox'

/** Resolve a tt-sandbox://app/... URL to a file inside root, or null if it points anywhere else. */
export function resolveSandboxFile(root: string, url: string): string | null {
  let u: URL
  try {
    u = new URL(url)
  } catch {
    return null
  }
  if (u.protocol !== `${SANDBOX_SCHEME}:` || u.host !== 'app') return null
  let rel: string
  try {
    rel = decodeURIComponent(u.pathname).replace(/^\/+/, '')
  } catch {
    return null
  }
  const base = path.resolve(root)
  const file = path.resolve(base, rel)
  if (file === base || !file.startsWith(base + path.sep)) return null
  return file
}
