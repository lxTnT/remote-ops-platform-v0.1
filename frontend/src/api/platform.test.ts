import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  platformApi,
  setSessionExpiredHandler,
} from './platform'

afterEach(() => {
  setSessionExpiredHandler(null)
  vi.unstubAllGlobals()
})

describe('platform API session handling', () => {
  it('notifies the app when any child request receives an expired session', async () => {
    const sessionExpired = vi.fn()
    setSessionExpiredHandler(sessionExpired)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({
          error: { code: 'AUTHENTICATION_REQUIRED', message: 'Authentication required' },
        }),
      }),
    )

    await expect(platformApi.listHospitals({})).rejects.toMatchObject({
      status: 401,
      code: 'AUTHENTICATION_REQUIRED',
    })
    expect(sessionExpired).toHaveBeenCalledOnce()
  })
})
