import { createUuid } from '@/uuid'

interface DesktopContext {
  leaseId: string
  collaborationId?: string
}

function rememberDesktopContext(target: Window, context: DesktopContext, openedByPlatform: boolean) {
  try {
    target.sessionStorage.setItem(
      'remote-ops-desktop-context',
      JSON.stringify({ ...context, openedByPlatform }),
    )
  } catch {
    // A storage restriction must not prevent the authorized desktop handoff.
  }
}

export function openDesktopTab(path: '/v1/browser/handoff' | '/guacamole/', context: DesktopContext): Window | null {
  if (typeof window === 'undefined') return null

  // Guacamole stores a token for the old desktop in origin-scoped storage.
  // The new desktop authenticates using the Gateway's HttpOnly cookies.
  try {
    window.localStorage.removeItem('GUAC_AUTH_TOKEN')
  } catch {
    // The Gateway remains authoritative if local storage is unavailable.
  }

  const tab = window.open('about:blank', `remote-ops-guacamole-${createUuid()}`)
  if (tab) {
    tab.opener = null
    rememberDesktopContext(tab, context, true)
    tab.location.replace(path)
    return tab
  }

  rememberDesktopContext(window, context, false)
  window.location.assign(path)
  return null
}
