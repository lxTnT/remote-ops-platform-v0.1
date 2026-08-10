import { afterEach, describe, expect, it, vi } from 'vitest'

import { platformApi, setSessionExpiredHandler } from './platform'

afterEach(() => {
  setSessionExpiredHandler(null)
  vi.unstubAllGlobals()
})

describe('platform API session handling', () => {
  it('keeps lease labels in one list response and sends browser launch claims in POST bodies', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => [
          {
            id: 'lease-redacted-1',
            hospital_name: '脱敏医院',
            environment_name: '脱敏环境',
            workspace_name: '脱敏工作空间',
          },
        ],
      })
      .mockResolvedValueOnce({ ok: false, status: 303, json: async () => null })
    vi.stubGlobal('fetch', fetchMock)

    const leases = await platformApi.listMyLeases()
    await platformApi.redeemBrowserLaunch('opaque-launch-reference')

    expect(leases[0]?.hospital_name).toBe('脱敏医院')
    expect(fetchMock.mock.calls[0]?.[0]).toContain('/api/v1/leases/mine')
    expect(fetchMock.mock.calls[1]?.[0]).toBe('/v1/browser/redeem')
    expect(fetchMock.mock.calls[1]?.[0]).not.toContain(
      'opaque-launch-reference',
    )
    expect(
      JSON.parse((fetchMock.mock.calls[1]?.[1] as RequestInit).body as string),
    ).toEqual(
      expect.objectContaining({ launch_reference: 'opaque-launch-reference' }),
    )
  })

  it('notifies the app when any child request receives an expired session', async () => {
    const sessionExpired = vi.fn()
    setSessionExpiredHandler(sessionExpired)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({
          error: {
            code: 'AUTHENTICATION_REQUIRED',
            message: 'Authentication required',
          },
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
