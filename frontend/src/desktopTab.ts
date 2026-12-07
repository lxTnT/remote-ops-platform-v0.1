import { createUuid } from '@/uuid'

interface DesktopContext {
  leaseId: string
  collaborationId?: string
}

export type DesktopOpenMode = 'new-tab' | 'current-page'
type HandoffPath = '/v1/browser/handoff' | '/guacamole/'

export interface DesktopHandoff {
  isAvailable(): boolean
  open(path: HandoffPath, context: DesktopContext): Window | null
  cancel(): void
}

export const desktopPopupGuidance = '浏览器未能打开新标签页。请允许本站打开弹出式窗口后重试，也可以选择在本页打开。'
export const desktopOperationBusyGuidance = '上一次远程桌面连接仍在处理，请稍后重试。'

export class DesktopHandoffUnavailable extends Error {
  constructor() {
    super('Desktop handoff target is no longer available')
  }
}

export class DesktopOperationBusy extends Error {
  constructor() {
    super(desktopOperationBusyGuidance)
  }
}

const pendingHandoffs = new Set<DesktopHandoff>()
let desktopOperationBusy = false

export function isDesktopOperationBusy(): boolean {
  return desktopOperationBusy
}

/** A request may write a browser cookie after its original view disappears. */
export async function runDesktopOperation<T>(operation: () => Promise<T>): Promise<T> {
  if (desktopOperationBusy) throw new DesktopOperationBusy()
  desktopOperationBusy = true
  try {
    return await operation()
  } finally {
    desktopOperationBusy = false
  }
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

function isBlankTab(tab: Window): boolean {
  try {
    return !tab.closed && tab.location.href === 'about:blank'
  } catch {
    // The user may have navigated the tab away while the request was pending.
    return false
  }
}

function closeBlankTab(tab: Window | null): void {
  if (!tab || !isBlankTab(tab)) return
  try {
    tab.close()
  } catch {
    // Closing a browser window can be denied by browser policy.
  }
}

export function cancelPendingDesktopHandoffs(): void {
  for (const handoff of pendingHandoffs) handoff.cancel()
}

/** Reserve the destination in the original click/submit handler, before any request. */
export function prepareDesktopHandoff(mode: DesktopOpenMode): DesktopHandoff | null {
  if (typeof window === 'undefined' || (mode !== 'new-tab' && mode !== 'current-page')) return null
  let tab: Window | null = null
  if (mode === 'new-tab') {
    try {
      tab = window.open('about:blank', `remote-ops-guacamole-${createUuid()}`)
      if (!tab) return null
      tab.opener = null
      if (tab.opener !== null || !isBlankTab(tab)) throw new DesktopHandoffUnavailable()
    } catch {
      closeBlankTab(tab)
      return null
    }
  }

  let pending = true
  function finish(): void {
    pending = false
    pendingHandoffs.delete(handoff)
  }
  const handoff: DesktopHandoff = {
    isAvailable: () => pending && (tab === null || isBlankTab(tab)),
    open(path, context) {
      if (!handoff.isAvailable()) throw new DesktopHandoffUnavailable()

      // The new desktop authenticates with HttpOnly cookies. Remove only
      // Guacamole's old SPA token, immediately before the actual navigation.
      try {
        window.localStorage.removeItem('GUAC_AUTH_TOKEN')
      } catch {
        // The Gateway remains authoritative when local storage is unavailable.
      }
      if (tab) {
        rememberDesktopContext(tab, context, true)
        tab.location.replace(path)
      } else {
        rememberDesktopContext(window, context, false)
        window.location.assign(path)
      }
      finish()
      return tab
    },
    cancel() {
      if (!pending) return
      finish()
      closeBlankTab(tab)
    },
  }
  pendingHandoffs.add(handoff)
  return handoff
}
