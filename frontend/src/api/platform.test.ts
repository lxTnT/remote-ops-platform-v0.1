import { afterEach, describe, expect, it, vi } from 'vitest'
import { cancelPendingDesktopHandoffs, prepareDesktopHandoff } from '@/desktopTab'
import { desktopTabFixture } from '@/desktopTabTestFixture'

import {
  COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
  getEffectiveResourceOnboardingCertificatePolicy,
  isAppliedSummaryQuery,
  platformApi,
  setSessionExpiredHandler,
} from './platform'

afterEach(() => {
  cancelPendingDesktopHandoffs()
  setSessionExpiredHandler(null)
  window.localStorage.removeItem('GUAC_AUTH_TOKEN')
  vi.unstubAllGlobals()
})

describe('collaboration invitation count API', () => {
  it('declines an invitation with a scoped operation key and no lease details', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true, status: 200, json: async () => ({ declined: true }),
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(platformApi.collaboration?.decline('test/invite', 'test-op')).resolves.toEqual({ declined: true })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/collaboration/invitations/test%2Finvite/decline',
      expect.objectContaining({
        credentials: 'include', method: 'POST', body: '{}',
        headers: expect.objectContaining({ 'Idempotency-Key': 'test-op' }),
      }),
    )
  })

  it('uses only the pending count and ignores an obsolete unauthorized response', async () => {
    const expired = vi.fn()
    const controller = new AbortController()
    const fetchMock = vi.fn(async () => ({
      ok: false,
      status: 401,
      json: async () => ({ error: { code: 'AUTHENTICATION_REQUIRED' } }),
    }))
    setSessionExpiredHandler(expired)
    vi.stubGlobal('fetch', fetchMock)
    const count = platformApi.collaboration?.pendingInvitationCount?.(controller.signal)
    controller.abort()
    await expect(count).rejects.toMatchObject({ status: 401 })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/me/collaborations/pending-count',
      expect.objectContaining({ credentials: 'include', cache: 'no-store', signal: controller.signal }),
    )
    expect(expired).not.toHaveBeenCalled()
  })
})

describe('administrator access management API', () => {
  it('uses the access endpoints with room for filters and abortable calls', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ changed: true }),
    })
    vi.stubGlobal('fetch', fetchMock)
    vi.stubEnv('VITE_API_BASE_URL', 'https://example.test')
    vi.resetModules()
    try {
      const { platformApi: configuredApi } = await import('./platform')
      const signal = new AbortController().signal
      await configuredApi.listHospitalGrants({ group_id: 'group/test', limit: 20 }, signal)
      await configuredApi.addAccessGroupMember('group/test', 'user/test', signal)

      expect(fetchMock).toHaveBeenNthCalledWith(
        1,
        'https://example.test/api/v1/admin/hospital-grants?group_id=group%2Ftest&limit=20',
        expect.objectContaining({ signal, credentials: 'include' }),
      )
      expect(fetchMock).toHaveBeenNthCalledWith(
        2,
        'https://example.test/api/v1/admin/access-groups/group%2Ftest/members/user%2Ftest',
        expect.objectContaining({ method: 'PUT', signal, credentials: 'include' }),
      )
    } finally {
      vi.unstubAllEnvs()
      vi.resetModules()
    }
  })
})

describe('administrator environment options API', () => {
  it('serializes repeated option ids without collapsing them', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], total: 0, offset: 0, limit: 50 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listRemoteEnvironmentOptions?.({
      ids: ['environment-a', 'environment-a', 'environment-b'],
      limit: 50,
    })

    expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
      '/api/v1/admin/remote-environment-options?ids=environment-a&ids=environment-a&ids=environment-b&offset=0&limit=50',
    )
  })
})

describe('administrator user search API', () => {
  it('passes the server search, access filters, stable identity and pagination', async () => {
    const page = { items: [], total: 0, offset: 20, limit: 20 }
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => page })
    vi.stubGlobal('fetch', fetchMock)
    const signal = new AbortController().signal
    const result = await platformApi.listAccessUsers?.({
      q: '甲 & 乙', pendingOnly: true, activeOperatorsOnly: true, userId: 'stable-id', offset: 20, limit: 20,
    }, signal)
    const url = new URL(String(fetchMock.mock.calls[0][0]), 'http://localhost')
    expect(url.pathname).toBe('/api/v1/admin/access-users')
    expect(Object.fromEntries(url.searchParams)).toEqual({
      q: '甲 & 乙', pending_only: 'true', active_operators_only: 'true', user_id: 'stable-id',
      offset: '20', limit: '20',
    })
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ signal, credentials: 'include' })
    expect(result).toEqual(page)
  })
})

describe('administrator file transfer audit CSV', () => {
  const applied = {
    started_from: '2026-08-11T00:00:00Z',
    started_to: '2026-08-12T00:00:00Z',
    hospital_name: '脱敏%医院',
    offset: 20,
    limit: 20,
  }

  it('posts only the approved filters and reads CSV bytes without JSON parsing', async () => {
    const csv = new Blob(['\uFEFF开始时间（UTC）,方向,结果,字节数,租约编号\r\n'], { type: 'text/csv' })
    const parseJson = vi.fn()
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'Content-Type': 'text/csv; charset=utf-8' }),
      json: parseJson,
      blob: async () => csv,
    })
    vi.stubGlobal('fetch', fetchMock)
    const signal = new AbortController().signal
    await expect(platformApi.exportAdminFileTransferAudit!(applied, signal)).resolves.toBe(csv)
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      '/api/v1/admin/file-transfer-audit/export?started_from=2026-08-11T00%3A00%3A00Z&started_to=2026-08-12T00%3A00%3A00Z&hospital_name=%E8%84%B1%E6%95%8F%25%E5%8C%BB%E9%99%A2',
      expect.objectContaining({ method: 'POST', credentials: 'include', headers: { Accept: 'text/csv' }, signal }),
    )
    expect(parseJson).not.toHaveBeenCalled()
  })

  it('preserves session expiry handling for an unauthorized download', async () => {
    const expired = vi.fn()
    setSessionExpiredHandler(expired)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ error: { code: 'AUTHENTICATION_REQUIRED' } }),
    }))
    await expect(platformApi.exportAdminFileTransferAudit!(applied)).rejects.toMatchObject({
      status: 401,
      code: 'AUTHENTICATION_REQUIRED',
    })
    expect(expired).toHaveBeenCalledOnce()
  })
})

describe('administrator resource onboarding API', () => {
  it('reads the connection for one exact encoded instance without browser caching', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true, status: 200, json: async () => ({ editable: false, reason_code: 'WORKSPACE_IN_USE' }),
    })
    vi.stubGlobal('fetch', fetchMock)
    await platformApi.getAssetConnection!('synthetic/instance')
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      '/api/v1/admin/resource-onboarding/instances/synthetic%2Finstance/connection',
      expect.objectContaining({ credentials: 'include', cache: 'no-store' }),
    )
  })

  const operation = {
    id: 'operation-redacted',
    operation_key: '11111111-1111-4111-8111-111111111111',
    mode: 'CREATE',
    proxmox_node: 'synthetic-node',
    proxmox_vm_id: 901,
    pve_selection_marker: 'a'.repeat(64),
    pool_id: 'pool-redacted',
    dedicated_environment_id: null,
    instance_id: null,
    retry_of: null,
    status: 'QUEUED',
    stage: 'ACCEPTED',
    reason_code: 'NONE',
    credentials_received: true,
    result_instance_id: null,
  }

  it('uses the frozen capability and operation endpoints without putting secrets in the URL', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          available: true,
          modes: ['CREATE', 'CREDENTIAL_UPDATE'],
          reason_code: null,
          certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
          certificate_exception_approval:
            COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 202,
        json: async () => operation,
      })
    vi.stubGlobal('fetch', fetchMock)

    const capabilities = await platformApi.getResourceOnboardingCapabilities!()
    const created = await platformApi.createResourceOnboardingOperation!({
      operation_key: operation.operation_key,
      mode: 'CREATE',
      proxmox_node: operation.proxmox_node,
      proxmox_vm_id: operation.proxmox_vm_id,
      pve_selection_marker: operation.pve_selection_marker,
      pool_id: operation.pool_id,
      dedicated_environment_id: null,
      credentials: {
        hostname: '192.0.2.10',
        port: 3389,
        username: 'admin',
        password: 'secret-not-rendered',
        domain: null,
      },
    })

    expect(capabilities.available).toBe(true)
    expect(capabilities.certificate_policy).toBe('COMPANY_TEST_VM_EXCEPTION')
    expect(capabilities.certificate_exception_approval).toBe(
      COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
    )
    expect(created.status).toBe('QUEUED')
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      '/api/v1/admin/resource-onboarding/capabilities',
    )
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      '/api/v1/admin/resource-onboarding/operations',
    )
    expect(String(fetchMock.mock.calls[1]?.[0])).not.toContain(
      'secret-not-rendered',
    )
    const request = fetchMock.mock.calls[1]?.[1] as RequestInit
    expect(request.method).toBe('POST')
    expect(JSON.parse(String(request.body))).toMatchObject({
      mode: 'CREATE',
      credentials: { password: 'secret-not-rendered' },
    })
    expect(JSON.parse(String(request.body))).not.toHaveProperty(
      'certificate_exception_approval',
    )
  })

  it.each([
    [
      'legacy response without policy fields',
      { available: true, modes: [], reason_code: null },
      'STRICT',
    ],
    [
      'legacy strict response',
      {
        available: true,
        modes: [],
        reason_code: null,
        certificate_policy: 'STRICT_NLA',
      },
      'STRICT',
    ],
    [
      'valid company exception',
      {
        available: true,
        modes: [],
        reason_code: null,
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
        certificate_exception_approval:
          COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
      },
      'COMPANY_TEST_VM_EXCEPTION',
    ],
  ])(
    'normalizes %s to the effective policy',
    (_label, capabilities, expected) => {
      expect(
        getEffectiveResourceOnboardingCertificatePolicy(capabilities),
      ).toBe(expected)
    },
  )

  it.each([
    {
      label: 'unavailable capability',
      capabilities: {
        available: false,
        modes: [],
        reason_code: 'FEATURE_DISABLED',
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
        certificate_exception_approval:
          COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
      },
    },
    {
      label: 'missing approval reference',
      capabilities: {
        available: true,
        modes: [],
        reason_code: null,
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
      },
    },
    {
      label: 'wrong approval reference',
      capabilities: {
        available: true,
        modes: [],
        reason_code: null,
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
        certificate_exception_approval: 'OTHER-APPROVAL',
      },
    },
    {
      label: 'authorized capability with an error reason',
      capabilities: {
        available: true,
        modes: [],
        reason_code: 'ACTOR_NOT_AUTHORIZED',
        certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
        certificate_exception_approval:
          COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
      },
    },
  ])('does not normalize %s as a company exception', ({ capabilities }) => {
    expect(getEffectiveResourceOnboardingCertificatePolicy(capabilities)).toBe(
      null,
    )
  })

  it('confirms the original operation through the confirm endpoint and exposes fixed API errors', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ ...operation, status: 'COMPLETED' }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 404,
        json: async () => ({
          error: {
            code: 'OPERATION_NOT_FOUND',
            message: 'secret-not-rendered must never be shown',
          },
        }),
      })
    vi.stubGlobal('fetch', fetchMock)

    const confirmed = await platformApi.confirmResourceOnboardingOperation!(
      operation.id,
    )
    expect(confirmed.status).toBe('COMPLETED')
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      `/api/v1/admin/resource-onboarding/operations/${operation.id}/confirm`,
    )
    expect(
      JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body)),
    ).toEqual({})
    await expect(
      platformApi.getResourceOnboardingOperation!(operation.id),
    ).rejects.toMatchObject({ status: 404, code: 'OPERATION_NOT_FOUND' })
  })
})

describe('administrator PVE refresh status API', () => {
  const response = {
    schema_version: 1,
    server_time: '2026-10-04T02:00:00Z',
    state: 'RUNNING',
    reason_code: 'NONE',
    admission_enabled: true,
    capability_reported: true,
    report_at: '2026-10-04T01:59:30Z',
    report_fresh: true,
    last_success_at: null,
    eligible_count: 0,
    stale_count: null,
    pending_present: false,
    claim_active: false,
    target_seconds: 300,
    snapshot_ttl_seconds: 900,
  }

  it('uses the exact read-only GET endpoint and preserves nullable fields', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => response,
    })
    vi.stubGlobal('fetch', fetchMock)

    const result = await platformApi.getProxmoxRefreshStatus()

    expect(result.state).toBe('RUNNING')
    expect(result.eligible_count).toBe(0)
    expect(result.stale_count).toBeNull()
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      '/api/v1/admin/proxmox-refresh/status',
    )
    expect((fetchMock.mock.calls[0]?.[1] as RequestInit).method).toBe('GET')
  })

  it('rejects an unknown or malformed DTO without guessing its state', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ...response, state: 'UNKNOWN' }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(platformApi.getProxmoxRefreshStatus()).rejects.toMatchObject({
      code: 'INVALID_PVE_REFRESH_STATUS',
      status: 502,
    })
  })
})

describe('administrator workspace instance API', () => {
  it('uses dedicated admin paths for actual-value read-back', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          items: [],
          freshness: {
            server_time: '2026-08-27T00:00:00Z',
            data_updated_at: null,
            last_successful_refresh_at: '2026-08-27T00:00:00Z',
          },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ id: 'instance-redacted-1' }),
      })
    vi.stubGlobal('fetch', fetchMock)

    const listed = await platformApi.listAdminWorkspaceInstances!({
      status: 'AVAILABLE',
      poolId: 'pool-redacted',
      dedicatedEnvironmentId: 'environment-redacted',
      offset: 10,
      limit: 1,
    })
    await platformApi.getAdminWorkspaceInstance!('instance-redacted-1')

    expect(listed).toHaveLength(0)
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      '/api/v1/admin/workspace-instances?',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('status=AVAILABLE')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'pool_id=pool-redacted',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'dedicated_environment_id=environment-redacted',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('offset=10')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('limit=1')
    expect(String(fetchMock.mock.calls[1]?.[0])).toBe(
      '/api/v1/admin/workspace-instances/instance-redacted-1',
    )
  })
})

describe('browser handoff', () => {
  const leaseId = 'c8a5cef4-d4f3-4fbf-95d3-de2744ce5100'

  it('clears the Guacamole SPA auth token before opening a fresh handoff', () => {
    window.localStorage.setItem('GUAC_AUTH_TOKEN', 'revoked-token-redacted')
    const handoff = desktopTabFixture()
    vi.stubGlobal('open', vi.fn().mockReturnValue(handoff))
    const target = prepareDesktopHandoff('new-tab')!
    expect(handoff.opener).toBeNull()
    expect(handoff.location.replace).not.toHaveBeenCalled()

    expect(platformApi.openBrowserHandoff(leaseId, target)).toBe(handoff)
    expect(window.localStorage.getItem('GUAC_AUTH_TOKEN')).toBeNull()
    expect(handoff.sessionStorage.setItem).toHaveBeenCalledWith(
      'remote-ops-desktop-context',
      JSON.stringify({ leaseId, openedByPlatform: true }),
    )
    expect(handoff.location.replace).toHaveBeenCalledWith('/v1/browser/handoff')
  })

  it('opens each same-origin handoff in a fresh named tab context', () => {
    const handoff = desktopTabFixture()
    const secondHandoff = desktopTabFixture()
    const open = vi
      .fn()
      .mockReturnValueOnce(handoff)
      .mockReturnValueOnce(secondHandoff)
    vi.stubGlobal('open', open)

    expect(platformApi.openBrowserHandoff(leaseId, prepareDesktopHandoff('new-tab')!)).toBe(handoff)
    expect(platformApi.openBrowserHandoff(leaseId, prepareDesktopHandoff('new-tab')!)).toBe(secondHandoff)
    expect(open).toHaveBeenCalledTimes(2)
    const firstName = String(open.mock.calls[0]?.[1])
    const secondName = String(open.mock.calls[1]?.[1])
    expect(firstName).toMatch(/^remote-ops-guacamole-/)
    expect(secondName).toMatch(/^remote-ops-guacamole-/)
    expect(secondName).not.toBe(firstName)
    expect(handoff.opener).toBeNull()
    expect(secondHandoff.opener).toBeNull()
  })

  it('navigates the current page only when it is explicitly selected', () => {
    const assign = vi.fn()
    vi.stubGlobal('open', vi.fn().mockReturnValue(null))
    vi.stubGlobal('location', { assign })

    expect(prepareDesktopHandoff('new-tab')).toBeNull()
    expect(assign).not.toHaveBeenCalled()
    expect(window.sessionStorage.getItem('remote-ops-desktop-context')).toBeNull()
    expect(platformApi.openBrowserHandoff(leaseId, prepareDesktopHandoff('current-page')!)).toBeNull()
    expect(assign).toHaveBeenCalledWith('/v1/browser/handoff')
    expect(window.sessionStorage.getItem('remote-ops-desktop-context')).toBe(
      JSON.stringify({ leaseId, openedByPlatform: false }),
    )
    window.sessionStorage.removeItem('remote-ops-desktop-context')
  })

  it('cleans only blank reservations without closing handed-off or user-navigated tabs', () => {
    const owned = desktopTabFixture()
    const handedOff = desktopTabFixture()
    const moved = desktopTabFixture()
    vi.stubGlobal('open', vi.fn().mockReturnValueOnce(owned).mockReturnValueOnce(handedOff).mockReturnValueOnce(moved))
    prepareDesktopHandoff('new-tab')
    platformApi.openBrowserHandoff(leaseId, prepareDesktopHandoff('new-tab')!)
    const movingTarget = prepareDesktopHandoff('new-tab')!
    moved.location.href = '/users'

    expect(() => platformApi.openBrowserHandoff(leaseId, movingTarget)).toThrow()
    cancelPendingDesktopHandoffs()
    expect(owned.close).toHaveBeenCalledOnce()
    expect(handedOff.close).not.toHaveBeenCalled()
    expect(moved.close).not.toHaveBeenCalled()
  })
})

describe('platform API session handling', () => {
  it('sends hospital name search and page parameters without region', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 20, limit: 20, total: 41 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const page = await platformApi.listHospitals({
      q: '脱敏关键词',
      offset: 20,
      limit: 20,
    })

    const requestUrl = String(fetchMock.mock.calls[0]?.[0])
    expect(requestUrl).toContain('q=')
    expect(requestUrl).toContain('offset=20')
    expect(requestUrl).not.toContain('region=')
    expect(page.total).toBe(41)
  })

  it('sends repeated hospital IDs and never requests an unfiltered page for an empty selection', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 20, limit: 20, total: 23 }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const hospitalIds = [
      '7af460a6-7997-430b-b3df-dff6e7a84584',
      'fae22e36-ee54-4e26-86ee-0da2ee6cc781',
    ]

    await platformApi.listHospitals({ hospitalIds, q: '合成', offset: 20 })
    const url = new URL(String(fetchMock.mock.calls[0]?.[0]), 'https://synthetic.invalid')
    expect(url.pathname).toBe('/api/v1/hospitals')
    expect(url.searchParams.getAll('hospital_id')).toEqual(hospitalIds)
    expect(url.searchParams.get('q')).toBe('合成')
    expect(url.searchParams.get('offset')).toBe('20')
    await expect(platformApi.listHospitals({ hospitalIds: [] })).resolves.toEqual({
      items: [],
      offset: 0,
      limit: 20,
      total: 0,
    })
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it('normalizes refresh-aware resource collection envelopes without breaking arrays', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        items: [],
        freshness: {
          server_time: '2026-08-27T00:00:00Z',
          data_updated_at: null,
          last_successful_refresh_at: '2026-08-27T00:00:00Z',
        },
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const instances = await platformApi.listWorkspaceInstances()

    expect(instances).toHaveLength(0)
    expect(instances.freshness?.data_updated_at).toBeNull()
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'include_freshness=true',
    )
  })

  it('sends server-side resource filters and preserves page counts', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        items: [],
        freshness: {
          server_time: '2026-08-27T00:00:00Z',
          data_updated_at: null,
          last_successful_refresh_at: '2026-08-27T00:00:00Z',
        },
        total: 50,
        offset: 10,
        limit: 10,
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const environments = await platformApi.listRemoteEnvironments!({
      name: '脱敏环境',
      status: 'ENABLED',
      summary_state: 'AVAILABLE',
      summary_sort: 'CAPACITY',
      offset: 10,
      limit: 10,
    })

    expect(environments.total).toBe(50)
    expect(environments.offset).toBe(10)
    expect(environments.limit).toBe(10)
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'name=%E8%84%B1%E6%95%8F%E7%8E%AF%E5%A2%83',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('status=ENABLED')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'summary_state=AVAILABLE',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      'summary_sort=CAPACITY',
    )
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('offset=10')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('limit=10')
    await platformApi.listRemoteEnvironments!({ limit: 1 })
    expect(String(fetchMock.mock.calls[1]?.[0])).not.toContain('summary_state')
    expect(String(fetchMock.mock.calls[1]?.[0])).not.toContain('summary_sort')
  })

  it('keeps a valid applied summary query receipt on an empty envelope page', async () => {
    const receipt = {
      summary_state: 'AVAILABLE',
      summary_sort: 'CAPACITY',
    }
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        items: [],
        freshness: {
          server_time: '2026-09-12T00:00:00Z',
          data_updated_at: null,
          last_successful_refresh_at: '2026-09-12T00:00:00Z',
        },
        applied_summary_query: receipt,
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const environments = await platformApi.listRemoteEnvironments!()

    expect(environments).toHaveLength(0)
    expect(environments.applied_summary_query).toEqual(receipt)
  })

  it('preserves a legal null-valued applied summary query receipt', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        items: [],
        freshness: {
          server_time: '2026-09-12T00:00:00Z',
          data_updated_at: null,
          last_successful_refresh_at: '2026-09-12T00:00:00Z',
        },
        applied_summary_query: {
          summary_state: null,
          summary_sort: null,
        },
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const environments = await platformApi.listRemoteEnvironments!()

    expect(environments.applied_summary_query).toEqual({
      summary_state: null,
      summary_sort: null,
    })
  })

  it.each([
    ['missing key', undefined, true],
    [
      'undefined value',
      { summary_state: undefined, summary_sort: 'CAPACITY' },
      false,
    ],
    ['missing required field', { summary_state: 'AVAILABLE' }, false],
    [
      'wrong summary state',
      { summary_state: 'WRONG', summary_sort: null },
      false,
    ],
    [
      'wrong summary sort',
      { summary_state: null, summary_sort: 'WRONG' },
      false,
    ],
    ['array', [], false],
    [
      'extra key',
      { summary_state: null, summary_sort: null, extra: false },
      false,
    ],
  ])(
    'normalizes an invalid applied summary query receipt (%s) to null',
    async (_label, value, missing) => {
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({
          items: [],
          freshness: {
            server_time: '2026-09-12T00:00:00Z',
            data_updated_at: null,
            last_successful_refresh_at: '2026-09-12T00:00:00Z',
          },
          ...(missing ? {} : { applied_summary_query: value }),
        }),
      })
      vi.stubGlobal('fetch', fetchMock)

      const environments = await platformApi.listRemoteEnvironments!()

      expect(environments.applied_summary_query).toBeNull()
    },
  )

  it('normalizes a plain list response with an explicit null receipt', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [{ id: 'environment-redacted-1' }],
    })
    vi.stubGlobal('fetch', fetchMock)

    const environments = await platformApi.listRemoteEnvironments!()

    expect(environments).toHaveLength(1)
    expect(environments.applied_summary_query).toBeNull()
  })

  it('exports a strict applied summary query shape guard', () => {
    expect(
      isAppliedSummaryQuery({
        summary_state: 'PENDING_UPDATE',
        summary_sort: null,
      }),
    ).toBe(true)
    expect(
      isAppliedSummaryQuery({ summary_state: null, summary_sort: null }),
    ).toBe(true)
    expect(isAppliedSummaryQuery([])).toBe(false)
    expect(
      isAppliedSummaryQuery({
        summary_state: null,
        summary_sort: null,
        extra: true,
      }),
    ).toBe(false)
  })

  it('preserves safe server validation details for field-level form mapping', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 422,
      json: async () => ({
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Request validation failed',
          details: [{ loc: ['body', 'vm_name'], msg: 'Field required' }],
        },
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      platformApi.updateWorkspaceInstance?.('instance-redacted', {
        vm_name: '脱敏工作空间',
      }),
    ).rejects.toMatchObject({
      code: 'VALIDATION_ERROR',
      details: [{ loc: ['body', 'vm_name'], msg: 'Field required' }],
    })
  })

  it('normalizes an empty refresh-aware sync run envelope', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        items: [],
        freshness: {
          server_time: '2026-08-27T00:00:00Z',
          data_updated_at: null,
          last_successful_refresh_at: '2026-08-27T00:00:00Z',
        },
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const runs = await platformApi.listSyncRuns()

    expect(runs).toHaveLength(0)
    expect(runs.freshness?.data_updated_at).toBeNull()
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      '/api/v1/sync/runs?offset=0&limit=20&include_freshness=true',
    )
  })

  it('keeps lease labels in one list response and sends browser launch claims in POST bodies', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          items: [
            {
              id: 'lease-redacted-1',
              hospital_name: '脱敏医院',
              environment_name: '脱敏环境',
              workspace_name: '脱敏工作空间',
            },
          ],
          offset: 0,
          limit: 50,
          total: 1,
        }),
      })
      .mockResolvedValueOnce({ ok: false, status: 303, json: async () => null })
    vi.stubGlobal('fetch', fetchMock)

    const leases = await platformApi.listMyLeases()
    await platformApi.redeemBrowserLaunch(
      'opaque-launch-reference',
      'stable-redeem-attempt',
    )

    expect(leases.items[0]?.hospital_name).toBe('脱敏医院')
    expect(fetchMock.mock.calls[0]?.[0]).toContain('/api/v1/leases/mine')
    expect(fetchMock.mock.calls[1]?.[0]).toBe('/v1/browser/redeem')
    expect(fetchMock.mock.calls[1]?.[0]).not.toContain(
      'opaque-launch-reference',
    )
    expect(
      JSON.parse((fetchMock.mock.calls[1]?.[1] as RequestInit).body as string),
    ).toEqual(
      expect.objectContaining({
        launch_reference: 'opaque-launch-reference',
        redeem_attempt_id: 'stable-redeem-attempt',
      }),
    )
  })

  it('sends an explicit lease scope while preserving the legacy call shape', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 20, limit: 20, total: 0 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listMyLeases(20, 20, 'history', {
      status: 'RELEASED',
      ended_from: '2026-08-01',
      ended_to: '2026-08-31',
    })

    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      '/api/v1/leases/mine?offset=20&limit=20&scope=history&status=RELEASED&ended_from=2026-08-01&ended_to=2026-08-31',
    )
  })

  it('serializes optional UTC history bounds and administrator paging order', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 0, limit: 20, total: 0 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listMyLeases(0, 20, 'history', {
      ended_at_from: '2026-08-01T00:00:00+08:00',
      ended_at_before: '2026-08-02T00:00:00+08:00',
    })
    await platformApi.listAdminWorkspaceLeases({ sort: 'due_desc', offset: 20 })

    const history = new URL(fetchMock.mock.calls[0]?.[0], 'http://localhost')
    expect(history.searchParams.get('ended_at_from')).toBe('2026-08-01T00:00:00+08:00')
    expect(history.searchParams.get('ended_at_before')).toBe('2026-08-02T00:00:00+08:00')
    const dashboard = new URL(fetchMock.mock.calls[1]?.[0], 'http://localhost')
    expect(dashboard.searchParams.get('sort')).toBe('due_desc')
    expect(dashboard.searchParams.get('offset')).toBe('20')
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

    const request = new AbortController()
    await expect(platformApi.listHospitals({}, request.signal)).rejects.toMatchObject({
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

  it('preserves an omitted workspace instance status in PATCH bodies', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'instance-redacted-1' }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.updateWorkspaceInstance?.('instance-redacted-1', {
      vm_name: '脱敏工作空间',
    })

    const [, request] = fetchMock.mock.calls[0]
    expect(request.method).toBe('PATCH')
    expect(JSON.parse(request.body as string)).toEqual({
      vm_name: '脱敏工作空间',
    })
  })

  it('implements admin query contracts and accepts a stable reconnect attempt id', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 0, limit: 20, total: 0 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listAdminWorkspaceLeases({
      current_only: true,
      hospital_id: 'hospital-redacted',
      user_id: 'user-redacted',
      started_from: '2026-08-11T00:00:00.000Z',
      started_to: '2026-08-11T04:00:00.000Z',
      offset: 20,
      limit: 20,
    })
    await platformApi.listAdminAuditLogs({
      actor_user_id: 'actor-redacted',
      object_id: 'object-redacted',
      offset: 0,
      limit: 20,
    })
    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 303,
      json: async () => null,
    })
    await platformApi.reconnectBrowserSession('stable-attempt-redacted')

    const workspaceQuery = String(fetchMock.mock.calls[0]?.[0])
    expect(workspaceQuery).toContain('/api/v1/admin/workspace-leases?')
    expect(workspaceQuery).toContain('hospital_id=hospital-redacted')
    expect(workspaceQuery).toContain('user_id=user-redacted')
    expect(workspaceQuery).toContain(
      'started_from=2026-08-11T00%3A00%3A00.000Z',
    )
    expect(workspaceQuery).toContain('started_to=2026-08-11T04%3A00%3A00.000Z')
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      'actor_user_id=actor-redacted',
    )
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      'object_id=object-redacted',
    )
    expect(
      JSON.parse((fetchMock.mock.calls[2]?.[1] as RequestInit).body as string),
    ).toEqual({ reconnect_attempt_id: 'stable-attempt-redacted' })
  })

  it('sends the exact admin lease ID and includes history in a bounded GET', async () => {
    const leaseId = 'aaaaaaaa-1111-2222-3333-444444444444'
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 0, limit: 1, total: 0 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listAdminWorkspaceLeases({
      lease_id: leaseId,
      current_only: false,
      offset: 0,
      limit: 1,
    })

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    const url = new URL(path, 'http://localhost')
    expect(url.pathname).toBe('/api/v1/admin/workspace-leases')
    expect(Object.fromEntries(url.searchParams)).toEqual({
      lease_id: leaseId,
      current_only: 'false',
      offset: '0',
      limit: '1',
    })
    expect(init.method ?? 'GET').toBe('GET')
  })

  it('sends classified audit scope and paginates the exact read-only timeline request', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], offset: 0, limit: 20, total: 0 }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.listAdminWorkspaceLeases({ scope: 'history', hospital_name: '示例 医院' })
    await platformApi.listAdminAuditLogs({ category: 'PASSWORD' })
    await platformApi.getAdminLeaseAuditTimeline?.('lease-redacted', { offset: 20, limit: 20 })

    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('scope=history')
    const search = new URL(String(fetchMock.mock.calls[0]?.[0]), 'https://example.test').searchParams
    expect(search.get('hospital_name')).toBe('示例 医院')
    expect(search.has('hospital_id')).toBe(false)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('category=PASSWORD')
    const [path, init] = fetchMock.mock.calls[2] as [string, RequestInit]
    expect(path).toBe('/api/v1/admin/workspace-leases/lease-redacted/audit-timeline?offset=20&limit=20')
    expect(init.method ?? 'GET').toBe('GET')
  })

  it('sends scoped lease option lookups and independent search fields', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ok:true,status:200,json:async()=>({items:[]})})
    vi.stubGlobal('fetch',fetchMock)
    await platformApi.listLeaseOptions?.({kind:'asset',scope:'history',hospital_id:'hospital',remote_environment_id:'environment',q:'VM 103',offset:20})
    await platformApi.listAdminWorkspaceLeases({user_name:'demo',environment_name:'示例环境',asset:'VM 103'})
    const urls=fetchMock.mock.calls.map(call=>new URL(String(call[0]),'https://example.test'))
    expect(urls[0]!.pathname).toBe('/api/v1/admin/workspace-lease-options')
    expect(Object.fromEntries(urls[0]!.searchParams)).toMatchObject({kind:'asset',scope:'history',hospital_id:'hospital',remote_environment_id:'environment',q:'VM 103',offset:'20'})
    expect(Object.fromEntries(urls[1]!.searchParams)).toMatchObject({user_name:'demo',environment_name:'示例环境',asset:'VM 103'})
  })

  it('sends user disconnect as a separate idempotent lease command', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'lease-redacted-1', status: 'DISCONNECTING' }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.disconnectLease('lease-redacted-1', {
      idempotency_key: 'disconnect-operation-redacted',
    })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/leases/lease-redacted-1/disconnect',
      expect.objectContaining({
        method: 'POST',
        credentials: 'include',
        body: JSON.stringify({
          idempotency_key: 'disconnect-operation-redacted',
        }),
      }),
    )
  })

  it('keeps release recovery behind the admin endpoint and idempotency body', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        lease_status: 'RELEASING',
        release_delivery_status: 'FAILED',
        blocker_reason: 'REVOKE_DEAD_LETTER',
        required_count: 1,
        succeeded_count: 0,
        pending_count: 0,
        failed_count: 1,
        rearmed_count: 0,
        idempotent_replay: false,
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    await platformApi.getReleaseRecovery?.('lease-redacted')
    await platformApi.retryReleaseRecovery?.('lease-redacted', {
      idempotency_key: 'recovery-key-redacted',
    })

    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      '/api/v1/admin/workspace-leases/lease-redacted/release-recovery',
    )
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      '/api/v1/admin/workspace-leases/lease-redacted/release-recovery/retry',
    )
    expect(
      JSON.parse((fetchMock.mock.calls[1]?.[1] as RequestInit).body as string),
    ).toEqual({ idempotency_key: 'recovery-key-redacted' })
    await platformApi.recheckReleaseRecovery?.('lease-redacted')
    expect(fetchMock.mock.calls[2]?.[0]).toBe(
      '/api/v1/admin/workspace-leases/lease-redacted/release-recovery/recheck',
    )
    expect((fetchMock.mock.calls[2]?.[1] as RequestInit).method).toBe('POST')
  })
})
