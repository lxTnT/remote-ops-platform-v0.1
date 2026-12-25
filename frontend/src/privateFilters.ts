// Keep text filters out of both the URL and persisted History.state. Back/forward
// within this tab can restore them until logout, reload or bounded eviction.
const entries = new Map<string, { user: string; path: string; values: string }>()
const privateKeys = new Set([
  'q', 'keyword', 'owner', 'guest', 'asset', 'hospital_name', 'user_name',
  'environment_name', 'operator_name', 'action', 'object_type', 'actor_user_id',
  'user_id', 'hospital_id', 'remote_environment_id', 'workspace_instance_id',
])

export function clearPrivateFilters() {
  entries.clear()
}

export function writeFilters(
  path: string, params: URLSearchParams, user: string, push: boolean,
) {
  const visible = new URLSearchParams()
  const hidden = new URLSearchParams()
  params.forEach((value, key) => {
    if (privateKeys.has(key)) hidden.append(key, value)
    else visible.append(key, value)
  })
  const url = path + (visible.size ? `?${visible}` : '')
  const state = { ...window.history.state }
  delete state.privateFilters
  if (hidden.size) {
    const key = crypto.getRandomValues(new Uint32Array(4)).join('-')
    entries.set(key, { user, path, values: hidden.toString() })
    if (entries.size > 100) entries.delete(entries.keys().next().value!)
    state.privateFilters = key
  }
  window.history[push ? 'pushState' : 'replaceState'](state, '', url)
}

export function readFilters(user: string): URLSearchParams {
  const path = window.location.pathname
  const params = new URLSearchParams(window.location.search)
  const key = window.history.state?.privateFilters
  const entry = entries.get(key)
  const legacy = [...params.keys()].some((name) => privateKeys.has(name))
  if (entry?.user === user && entry.path === path) {
    new URLSearchParams(entry.values).forEach((value, name) => params.set(name, value))
  } else if (key) {
    params.delete('offset')
  }
  if (legacy || (key && !entry)) writeFilters(path, params, user, false)
  return params
}
