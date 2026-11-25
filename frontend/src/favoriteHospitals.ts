export const favoriteHospitalLimit = 50

const hospitalIdPattern = /^[a-f\d]{8}(-[a-f\d]{4}){3}-[a-f\d]{12}$/i

function storageKey(userId: string): string {
  return `remote-ops:favorite-hospitals:${userId}`
}

export function readFavoriteHospitals(userId: string): string[] {
  const stored = window.localStorage.getItem(storageKey(userId))
  if (!stored) return []
  let value: unknown
  try {
    value = JSON.parse(stored)
  } catch {
    // An invalid saved preference can be replaced by a new selection.
    return []
  }
  if (!Array.isArray(value)) return []

  const ids = new Set<string>()
  for (const id of value) {
    if (typeof id === 'string' && hospitalIdPattern.test(id)) ids.add(id.toLowerCase())
    if (ids.size >= favoriteHospitalLimit) break
  }
  return [...ids]
}

export function writeFavoriteHospitals(userId: string, ids: string[]): void {
  window.localStorage.setItem(storageKey(userId), JSON.stringify(ids))
}
