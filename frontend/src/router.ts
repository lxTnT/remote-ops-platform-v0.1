import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'

export type Route =
  | { name: 'directory' }
  | { name: 'hospital'; id: string }
  | { name: 'sessions' }
  | { name: 'sync' }
  | { name: 'admin-users' }

export function parseRoute(pathname = window.location.pathname): Route {
  const normalized = pathname.replace(/\/+$/, '') || '/'
  const hospitalMatch = normalized.match(/^\/hospitals\/([^/]+)$/)
  if (hospitalMatch?.[1])
    return { name: 'hospital', id: decodeURIComponent(hospitalMatch[1]) }
  if (normalized === '/sessions') return { name: 'sessions' }
  if (normalized === '/admin/sync') return { name: 'sync' }
  if (normalized === '/admin/users') return { name: 'admin-users' }
  return { name: 'directory' }
}

export function navigate(route: Route): void {
  const path =
    route.name === 'directory'
      ? '/'
      : route.name === 'sync'
        ? '/admin/sync'
        : route.name === 'sessions'
          ? '/sessions'
          : route.name === 'admin-users'
            ? '/admin/users'
            : `/hospitals/${encodeURIComponent(route.id)}`
  window.history.pushState({}, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function useRouter(): Ref<Route> {
  const route = ref<Route>(parseRoute())
  const update = () => {
    route.value = parseRoute()
  }
  onMounted(() => window.addEventListener('popstate', update))
  onBeforeUnmount(() => window.removeEventListener('popstate', update))
  return route
}
