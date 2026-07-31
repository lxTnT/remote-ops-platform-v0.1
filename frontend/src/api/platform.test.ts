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

  it('sends the PATCH payload without the immutable hospital relationship', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'environment-redacted-1' }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.updateRemoteEnvironment('environment-redacted-1', {
      name: '脱敏环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: '脱敏厂商',
      vpn_auth_type: '人工认证',
      workspace_policy: 'DEDICATED',
      status: 'ENABLED',
      instructions: null,
    })

    const [, request] = fetchMock.mock.calls[0]
    expect(request.method).toBe('PATCH')
    expect(JSON.parse(request.body as string)).toEqual({
      name: '脱敏环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: '脱敏厂商',
      vpn_auth_type: '人工认证',
      workspace_policy: 'DEDICATED',
      status: 'ENABLED',
      instructions: null,
    })
  })
})
