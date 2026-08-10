export interface HealthStatus {
  status: string
  service: string
  version: string
  timestamp: string
}

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? ''
// The backend keeps its direct /health route for container probes.  The
// same-origin Nginx contract exposes that route as /api/health; local Vite
// development may still point directly at a backend base URL.
const healthPath = apiBaseUrl ? `${apiBaseUrl}/health` : '/api/health'

export async function fetchHealth(signal?: AbortSignal): Promise<HealthStatus> {
  const response = await fetch(healthPath, {
    headers: { Accept: 'application/json' },
    signal,
  })
  if (!response.ok) {
    throw new Error(`Health request failed with status ${response.status}`)
  }
  return (await response.json()) as HealthStatus
}
