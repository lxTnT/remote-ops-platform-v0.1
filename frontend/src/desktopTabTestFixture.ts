import { vi } from 'vitest'

export function desktopTabFixture() {
  const location = { href: 'about:blank', replace: vi.fn((path: string) => { location.href = path }) }
  return {
    closed: false,
    opener: window as Window | null,
    sessionStorage: { setItem: vi.fn() },
    location,
    close: vi.fn(),
  }
}

export function mockDesktopTab(): void {
  vi.stubGlobal('open', vi.fn(() => desktopTabFixture()))
}
