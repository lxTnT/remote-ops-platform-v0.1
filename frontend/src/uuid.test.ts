import { afterEach, describe, expect, it, vi } from 'vitest'

import { SECURE_UUID_UNAVAILABLE, SecureUuidError, createUuid } from './uuid'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('createUuid', () => {
  it('uses randomUUID when the browser exposes it', () => {
    vi.stubGlobal('crypto', {
      randomUUID: () => '00000000-0000-4000-8000-000000000001',
      getRandomValues: vi.fn(),
    })

    expect(createUuid()).toBe('00000000-0000-4000-8000-000000000001')
  })

  it('falls back to getRandomValues and sets RFC 4122 version and variant bits', () => {
    vi.stubGlobal('crypto', {
      getRandomValues: (bytes: Uint8Array) => {
        bytes.fill(0)
        return bytes
      },
    })

    expect(createUuid()).toBe('00000000-0000-4000-8000-000000000000')
  })

  it('fails closed when secure browser randomness is unavailable', () => {
    vi.stubGlobal('crypto', {})

    expect(() => createUuid()).toThrow(SecureUuidError)
    expect(() => createUuid()).toThrowError(
      expect.objectContaining({ code: SECURE_UUID_UNAVAILABLE }),
    )
  })
})
