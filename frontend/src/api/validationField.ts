import { ApiError } from './platform'

/** Match a published form field without projecting server messages or input values. */
export function validationField<T extends string>(error: unknown, allowed: readonly T[]): T | undefined {
  if (!(error instanceof ApiError) || error.status !== 422 || !error.details) return undefined
  const details = Array.isArray(error.details) ? error.details : [error.details]
  for (const value of details) {
    if (!value || typeof value !== 'object') continue
    const entry = value as { field?: unknown; loc?: unknown }
    const location = Array.isArray(entry.loc) && entry.loc[0] === 'body' ? entry.loc.at(-1) : undefined
    const match = allowed.find((field) => field === (entry.field ?? location))
    if (match) return match
  }
  return undefined
}
