import { useEffect, useState } from 'react'

interface PublicConfig { email_verification: boolean }
const FALLBACK: PublicConfig = { email_verification: true }
let configPromise: Promise<PublicConfig> | undefined

/** GET /v1/config once; without an answer, assume the defaults. */
export function loadConfig(): Promise<PublicConfig> {
  configPromise ??= fetch('/v1/config')
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error('config'))))
    .catch(() => FALLBACK)
  return configPromise
}

export function usePublicConfig(): PublicConfig {
  const [config, setConfig] = useState(FALLBACK)
  useEffect(() => {
    let live = true
    void loadConfig().then((c) => live && setConfig(c))
    return () => {
      live = false
    }
  }, [])
  return config
}
