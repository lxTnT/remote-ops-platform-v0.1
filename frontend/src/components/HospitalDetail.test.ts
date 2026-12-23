import { flushPromises, mount } from '@vue/test-utils'
import { durationFixture } from './settingsTestFixture'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  ApiError,
  type HospitalDetailsResponse,
  type PlatformApi,
  type RemoteEnvironment,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { cancelPendingDesktopHandoffs } from '@/desktopTab'
import { mockDesktopTab } from '@/desktopTabTestFixture'

import HospitalDetail from './HospitalDetail.vue'
import WorkspaceRequestModal from './WorkspaceRequestModal.vue'

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
}

const operator = {
  id: 'operator-redacted',
  name: '脱敏运维',
  role: 'OPERATOR' as const,
  status: 'ACTIVE' as const,
}

const operatorHospital = {
  id: 'hospital-redacted-operator',
  external_hospital_id: 'external-redacted-operator',
  feishu_record_id: null,
  name: '脱敏医院-运维',
  source_status: 'ACTIVE',
  enabled: true,
  remote_status: 'ENABLED' as const,
  source_updated_at: null,
  last_synced_at: null,
  remote_environments: [
    {
      id: 'environment-redacted-operator',
      name: '脱敏环境-测试',
      environment_type: 'TEST' as const,
      vpn_vendor: null,
      vpn_auth_type: null,
      workspace_policy: 'DEDICATED' as const,
      status: 'ENABLED' as const,
      instructions: null,
      computed_state: 'READY' as const,
      requestable: true,
    },
  ],
}

function occupiedPool(overrides: Partial<RemoteEnvironment> = {}): RemoteEnvironment {
  return {
    ...operatorHospital.remote_environments[0],
    hospital_id: operatorHospital.id,
    workspace_policy: 'POOL',
    computed_state: 'UNAVAILABLE',
    requestable: false,
    availability_error_code: 'WORKSPACE_BUSY',
    availability_summary: {
      schema_version: 1,
      state: 'BUSY_OR_BLOCKED',
      observation_state: 'MIXED',
      reason_codes: [],
      capacity_confirmed_available: 0,
      capacity_unknown: 0,
      capacity_unavailable: 2,
      capacity_total: 2,
      capacity_state: 'EXACT',
      last_success_at: null,
      last_attempt_at: null,
    },
    occupancy: {
      state: 'CAPACITY',
      display_name: null,
      is_self: false,
      phase: '共享池容量摘要',
      started_at: null,
      expected_end_at: null,
      observed_at: '2026-08-11T01:01:00Z',
      capacity_total: 2,
      capacity_available: 0,
      pool_details: {
        occupants: [{ display_name: '运维甲', is_self: false, status: 'IN_USE' }],
        unavailable: [{ reason: 'OFFLINE', count: 1 }],
      },
    },
    ...overrides,
  }
}

function availablePool(): RemoteEnvironment {
  const environment = occupiedPool({
    computed_state: 'READY',
    requestable: true,
    availability_error_code: null,
    occupancy: null,
  })
  environment.availability_summary = {
    ...environment.availability_summary!,
    state: 'AVAILABLE',
    capacity_confirmed_available: 1,
    capacity_unavailable: 1,
  }
  return environment
}

function detailWith(environment: RemoteEnvironment): HospitalDetailsResponse {
  return { ...operatorHospital, remote_environments: [environment] }
}

function apiWith(detail: PlatformApi['getHospital']): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
    getWorkspaceDurationPolicy: vi.fn().mockResolvedValue(durationFixture()),
    logout: vi.fn(),
    loginLocal: vi.fn(),
    changePassword: vi.fn(),
    listLocalUsers: vi.fn(),
    createLocalUser: vi.fn(),
    updateLocalUser: vi.fn(),
    resetLocalUserPassword: vi.fn(),
    unlockLocalUser: vi.fn(),
    listHospitals: vi.fn(),
    getHospital: detail,
    listSyncRuns: vi.fn(),
    listSyncErrors: vi.fn(),
    triggerSync: vi.fn(),
    getProxmoxRefreshStatus: vi.fn(),
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn().mockResolvedValue([]),
    renewLease: vi.fn(),
    disconnectLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn(),
    redeemBrowserLaunch: vi.fn(),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
  }
}

describe('HospitalDetail', () => {
  it('opens the access section for instructions and keeps lease actions outside it', async () => {
    const environment = {
      ...operatorHospital.remote_environments[0],
      instructions: '先完成本院 VPN 验证。\n处理结束后释放工作空间。',
      vpn_vendor: '示例 VPN',
      vpn_entry_configured: true,
      bastion_configured: false,
      file_upload_enabled: false,
      file_download_enabled: true,
    }
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(vi.fn().mockResolvedValue(detailWith(environment))),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const card = wrapper.get('.environment-card')
    const connection = card.get('details')
    expect(connection.attributes('open')).toBeDefined()
    expect(connection.get('summary').text()).toBe('医院接入信息')
    expect(connection.text()).toContain('示例 VPN')
    expect(card.get('button.primary-button').element.closest('details')).toBeNull()
    expect(card.get('[data-testid="workspace-asset-capacity"]').element.closest('details')).toBeNull()
    expect(card.get('[data-testid="environment-file-transfer-policy"]').text()).toBe('仅下载')
    expect(card.get('[data-testid="workspace-request-guidance"]').element.closest('details')).toBeNull()
    expect(card.get('[data-environment-type="TEST"]').text()).toBe('测试环境')
    expect(card.get('.environment-instructions').text()).toContain('先完成本院 VPN 验证。')
    expect(wrapper.findAll('a[href="/sessions"]')).toHaveLength(1)
    const masterData = wrapper.get('details.master-data-panel')
    expect(masterData.attributes('open')).toBeUndefined()
    expect(masterData.get('summary').text()).toBe('医院信息')
    expect(masterData.text()).not.toContain(operatorHospital.external_hospital_id)
    expect(wrapper.findAll('[data-testid="refresh-hospital"]')).toHaveLength(1)
    wrapper.unmount()
  })

  it('hides an empty section even when the previous private flags are present', async () => {
    const environment = {
      ...operatorHospital.remote_environments[0],
      vpn_vendor: ' ', vpn_auth_type: null, instructions: null,
      vpn_entry_configured: true, bastion_configured: true,
      vpn_entry: 'private-invalid', bastion_url: 'never-show',
    }
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(vi.fn().mockResolvedValue(detailWith(environment))), user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    expect(wrapper.get('.environment-card').text()).not.toMatch(/医院接入信息|private-invalid|never-show|认证凭据/)
    wrapper.unmount()
  })

  it('copies only published addresses and offers manual copying on failure', async () => {
    const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error('denied'))
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const environment = {
      ...operatorHospital.remote_environments[0],
      vpn_vendor: null, vpn_auth_type: null, instructions: null,
      access_vpn_entry: 'vpn.example.test:443', bastion_name: '示例入口',
      access_bastion_url: 'https://portal.example.test/login',
    }
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(vi.fn().mockResolvedValue(detailWith(environment))), user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    const access = wrapper.get('.environment-connection-details')
    expect(access.attributes('open')).toBeUndefined()
    expect(access.text()).toContain('示例入口')
    expect(access.text()).not.toMatch(/VPN 厂商|认证方式|未配置/)
    await access.get('[aria-label="复制VPN 入口"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith(environment.access_vpn_entry)
    expect(access.text()).toContain('已复制')
    await access.get('[aria-label="复制堡垒机地址"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith(environment.access_bastion_url)
    expect(access.text()).toContain('手动复制')
    wrapper.unmount()
  })

  it('hides published information when the post-acquisition read loses authorization', async () => {
    const getHospital = vi.fn().mockResolvedValueOnce(detailWith({
      ...operatorHospital.remote_environments[0]!,
      access_vpn_entry: 'vpn.example.test:443',
    })).mockRejectedValueOnce(new ApiError(404, 'HOSPITAL_NOT_FOUND', 'missing'))
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(getHospital), user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('vpn.example.test')
    await wrapper.get('.environment-card button.primary-button').trigger('click')
    wrapper.getComponent({ name: 'WorkspaceRequestModal' }).vm.$emit('acquired')
    await flushPromises()
    expect(wrapper.text()).not.toContain('vpn.example.test')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(true)
    wrapper.unmount()
  })

  beforeEach(mockDesktopTab)
  afterEach(() => {
    cancelPendingDesktopHandoffs()
    vi.unstubAllGlobals()
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
  })

  it('shows only configured access metadata, never legacy statuses', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-1',
      external_hospital_id: 'external-redacted-1',
      feishu_record_id: 'record-redacted-1',
      name: '脱敏医院-一',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED',
      source_updated_at: null,
      last_synced_at: '2026-08-11T00:00:00',
      remote_environments: [
        {
          id: 'environment-redacted-1',
          name: '脱敏环境-生产',
          environment_type: 'PRODUCTION',
          vpn_vendor: '脱敏厂商',
          vpn_auth_type: '人工认证',
          workspace_policy: 'DEDICATED',
          status: 'ENABLED',
          instructions: '请按受控流程完成人工认证。',
          vpn_entry_configured: true,
          bastion_configured: false,
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: admin,
        id: 'hospital-redacted-1',
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('脱敏医院-一')
    expect(wrapper.text()).toContain('时间格式异常')
    const access = wrapper.get('.environment-connection-details').text()
    expect(access).toContain('脱敏厂商')
    expect(access).toContain('人工认证')
    expect(access).not.toMatch(/已配置|未配置|待确认|VPN 入口|堡垒机|认证凭据/)
    expect(wrapper.get('[data-environment-type="PRODUCTION"]').text()).toBe('生产环境')
    const masterData = wrapper.get('section.master-data-panel')
    expect(masterData.text()).toContain('已启用')
    expect(masterData.text()).not.toContain('ACTIVE')
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    await masterData.get('[aria-label="复制飞书记录标识"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledExactlyOnceWith('record-redacted-1')
    expect(wrapper.text()).not.toContain('password-redacted')
    expect(wrapper.text()).not.toContain('token-redacted')
    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.find('[data-testid="workspace-request-guidance"]').exists()).toBe(false)
    expect(
      wrapper
        .findAll('.detail-grid > .panel')[0]
        ?.attributes('aria-labelledby'),
    ).toBe('environment-title')

    await wrapper
      .get('[data-testid="manage-hospital-remote-access"]')
      .trigger('click')
    expect(window.location.pathname).toBe('/admin/resources')
    expect(window.location.search).toBe('?hospital_id=hospital-redacted-1')
    await wrapper.get('[data-testid="edit-exact-hospital-environment"]').trigger('click')
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({
      hospital_id: 'hospital-redacted-1',
      environment_id: 'environment-redacted-1',
    })
  })

  it('shows server freshness and supports in-place manual refresh', async () => {
    const detail = {
      ...operatorHospital,
      freshness: {
        server_time: '2026-08-26T12:00:00Z',
        data_updated_at: '2026-08-26T11:59:00Z',
        last_successful_refresh_at: '2026-08-26T12:00:00Z',
      },
    }
    const getHospital = vi.fn().mockResolvedValue(detail)
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(getHospital), user: operator, id: detail.id },
    })
    await flushPromises()

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()

    expect(getHospital).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('最近刷新')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it('polls configuring environments with a bounded circuit and preserves stale detail data', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const configuringDetail = {
      ...operatorHospital,
      remote_status: 'CONFIGURING' as const,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          status: 'CONFIGURING' as const,
          requestable: false,
        },
      ],
    }
    const enabledDetail = {
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          status: 'ENABLED' as const,
          requestable: true,
        },
      ],
    }
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(configuringDetail)
      .mockRejectedValueOnce(new Error('poll-1'))
      .mockRejectedValueOnce(new Error('poll-2'))
      .mockRejectedValueOnce(new Error('poll-3'))
      .mockResolvedValue(enabledDetail)
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    await vi.advanceTimersByTimeAsync(5_000)
    await vi.advanceTimersByTimeAsync(5_000)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(getHospital).toHaveBeenCalledTimes(4)
    expect(wrapper.text()).toContain('状态可能陈旧')
    expect(wrapper.text()).toContain('脱敏医院-运维')

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()
    expect(getHospital).toHaveBeenCalledTimes(5)
    expect(wrapper.text()).not.toContain('状态可能陈旧')
    wrapper.unmount()
  })

  it('polls pending availability summaries every 15 seconds and caps attempts', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
    const pendingSummary = {
      schema_version: 1 as const,
      state: 'PENDING_UPDATE' as const,
      observation_state: 'PENDING_UPDATE' as const,
      reason_codes: ['INSTANCE_PROXMOX_STALE'],
      capacity_confirmed_available: 0,
      capacity_unknown: 1,
      capacity_unavailable: 0,
      capacity_total: 1,
      capacity_state: 'UNKNOWN' as const,
      last_success_at: null,
      last_attempt_at: null,
    }
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          availability_summary: pendingSummary,
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()
    expect(getHospital).toHaveBeenCalledTimes(1)

    for (let attempt = 0; attempt < 20; attempt += 1) {
      await vi.advanceTimersByTimeAsync(15_000)
      await flushPromises()
    }
    expect(getHospital).toHaveBeenCalledTimes(21)

    await vi.advanceTimersByTimeAsync(15_000)
    await flushPromises()
    expect(getHospital).toHaveBeenCalledTimes(21)
    wrapper.unmount()
  })

  it('does not let an older detail failure replace a newer detail result', async () => {
    let rejectOld: ((reason?: unknown) => void) | undefined
    let resolveNew: ((value: unknown) => void) | undefined
    const oldRefresh = new Promise((_resolve, reject) => {
      rejectOld = reject
    })
    const newDetail = {
      ...operatorHospital,
      id: 'hospital-redacted-new',
      name: '更新后的医院名称',
    }
    const newRefresh = new Promise((resolve) => {
      resolveNew = resolve
    })
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(operatorHospital)
      .mockReturnValueOnce(oldRefresh)
      .mockReturnValueOnce(newRefresh)
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await wrapper.setProps({ id: 'hospital-redacted-new' })
    resolveNew?.(newDetail)
    await flushPromises()
    rejectOld?.(new Error('stale detail refresh failure'))
    await flushPromises()

    expect(wrapper.text()).toContain('更新后的医院名称')
    expect(wrapper.text()).not.toContain('stale detail refresh failure')
    expect(wrapper.text()).not.toContain('医院详情加载失败')
    wrapper.unmount()
  })

  it('surfaces a backend contract gap instead of claiming configuration success', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-2',
      external_hospital_id: 'external-redacted-2',
      feishu_record_id: null,
      name: '脱敏医院-二',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'UNCONFIGURED',
      source_updated_at: null,
      last_synced_at: null,
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: admin,
        id: 'hospital-redacted-2',
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('远程环境暂时无法读取')
    expect(wrapper.text()).not.toContain('暂无远程环境')
    expect(
      wrapper.get('[data-testid="manage-hospital-remote-access"]').text(),
    ).toContain('集中配置远程访问')
  })

  it.each([
    ['object', { id: 'environment-redacted-operator' }],
    ['string', 'invalid-environment-list'],
    ['mixed members', [operatorHospital.remote_environments[0], null]],
  ])(
    'fails closed on an invalid environment readback: %s',
    async (_shape, remoteEnvironments) => {
      const api = apiWith(
        vi.fn().mockResolvedValue({
          ...operatorHospital,
          remote_environments: remoteEnvironments,
        }),
      )
      const wrapper = mount(HospitalDetail, {
        props: {
          api,
          user: operator,
          id: operatorHospital.id,
          initialEnvironmentId: 'environment-redacted-operator',
        },
      })
      await flushPromises()
      expect(wrapper.text()).toContain('远程环境暂时无法读取')
      expect(wrapper.text()).toContain('该环境的申请状态待确认')
      expect(wrapper.text()).not.toContain('暂无远程环境')
      expect(wrapper.find('.environment-card').exists()).toBe(false)
      expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
      expect(api.acquireLease).not.toHaveBeenCalled()
      wrapper.unmount()
    },
  )

  it('shows the stable redacted unavailable message for operators', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
          availability_message: '工作空间状态待确认，请稍后重试。',
          availability_summary: {
            schema_version: 1 as const,
            state: 'PENDING_UPDATE' as const,
            observation_state: 'PENDING_UPDATE' as const,
            reason_codes: ['INSTANCE_PROXMOX_STALE'],
            capacity_confirmed_available: 0,
            capacity_unknown: 1,
            capacity_unavailable: 0,
            capacity_total: 1,
            capacity_state: 'UNKNOWN' as const,
            last_success_at: null,
            last_attempt_at: null,
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    expect(
      wrapper.get('[data-testid="environment-availability-message"]').text(),
    ).toContain('工作空间状态待确认，请稍后重试。')
    expect(wrapper.text()).not.toContain('VM_EXTERNAL_STATUS_UNSAFE')
  })

  it('renders a redacted occupancy summary for operators', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          occupancy: {
            state: 'SELF',
            display_name: null,
            is_self: true,
            phase: 'RDP 已连接',
            started_at: '2026-08-11T01:00:00Z',
            expected_end_at: '2026-08-11T05:00:00Z',
            observed_at: '2026-08-11T01:01:00Z',
            capacity_total: null,
            capacity_available: null,
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const summary = wrapper.get('[data-testid="environment-occupancy-summary"]')
    expect(summary.text()).toContain('你正在使用')
    expect(summary.text()).toContain('预计释放（仅供参考）')
    expect(summary.text()).toContain('RDP 已连接')
    expect(
      summary
        .get('[data-testid="self-occupancy-sessions-link"]')
        .attributes('href'),
    ).toBe('/sessions')
    expect(
      summary.get('[data-testid="self-occupancy-sessions-link"]').text(),
    ).toBe('查看我的会话')
    expect(summary.text()).not.toContain('lease-redacted')
    expect(summary.text()).not.toContain('user-redacted')
    expect(summary.text()).not.toContain('opaque-connection-detail')
  })

  it('renders additive availability summaries and safely hides legacy capacity when absent', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          workspace_policy: 'POOL' as const,
          availability_summary: {
            schema_version: 1 as const,
            state: 'AVAILABLE' as const,
            observation_state: 'MIXED' as const,
            reason_codes: ['INSTANCE_PROXMOX_STALE'],
            capacity_confirmed_available: 1,
            capacity_unknown: 2,
            capacity_unavailable: 1,
            capacity_total: 4,
            capacity_state: 'PARTIAL' as const,
            last_success_at: null,
            last_attempt_at: null,
          },
          occupancy: {
            state: 'CAPACITY' as const,
            display_name: null,
            is_self: false,
            phase: '共享池容量摘要',
            started_at: null,
            expected_end_at: null,
            observed_at: '2026-08-11T01:01:00Z',
            capacity_total: 4,
            capacity_available: 1,
          },
        },
        {
          ...operatorHospital.remote_environments[0],
          id: 'environment-summary-missing',
          name: '缺少摘要环境',
          workspace_policy: 'POOL' as const,
          availability_summary: null,
          occupancy: {
            state: 'CAPACITY' as const,
            display_name: null,
            is_self: false,
            phase: '共享池容量摘要',
            started_at: null,
            expected_end_at: null,
            observed_at: '2026-08-11T01:01:00Z',
            capacity_total: 9,
            capacity_available: 8,
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const occupancy = wrapper.findAll(
      '[data-testid="environment-occupancy-summary"]',
    )
    expect(occupancy[0]?.text()).toContain('已确认 1、待确认 2、不可用 1')
    expect(occupancy[0]?.text()).not.toContain('共享池可用成员')
    expect(occupancy[1]?.text()).toContain('容量状态待确认')
    expect(occupancy[1]?.text()).not.toContain('8')
    expect(wrapper.findAll('[data-testid="workspace-asset-capacity"]').map((item) => item.text())).toEqual([
      '当前可申请 至少 1 台 / 已配置 4 台',
      '当前可申请 待确认 / 已配置 待确认',
    ])
  })

  it.each(['exact capacity summary', 'legacy asset occupancy'])(
    'blocks direct and shortcut requests with zero slots reported by %s',
    async (source) => {
      const expectedEndAt = new Date(Date.now() + 60 * 60_000).toISOString()
      const environment = occupiedPool({
        asset_list_enabled: true,
        workspace_policy: 'DEDICATED',
        availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
      })
      if (source === 'legacy asset occupancy') environment.availability_summary = null
      environment.occupancy!.pool_details = {
        occupants: [
          { display_name: '运维甲', is_self: false, status: 'IN_USE', expected_end_at: expectedEndAt },
          { display_name: null, is_self: false, status: 'IN_USE' },
        ],
        unavailable: [],
      }
      const api = apiWith(vi.fn().mockResolvedValue(detailWith(environment)))
      const wrapper = mount(HospitalDetail, {
        props: {
          api,
          user: operator,
          id: operatorHospital.id,
          initialEnvironmentId: environment.id,
        },
      })
      await flushPromises()

      const card = wrapper.get('.environment-card')
      expect(card.get('[data-testid="workspace-asset-capacity"]').text()).toBe(
        '当前可申请 0 台 / 已配置 2 台',
      )
      const occupants = card.findAll('[aria-label="资产当前占用"] li')
      expect(occupants[0]!.text()).toContain('运维甲 · 使用中')
      expect(occupants[0]!.text()).toContain('预计释放（仅供参考）')
      expect(occupants[0]!.text()).toContain(formatApiDateTime(expectedEndAt))
      expect(occupants[1]!.text()).toBe('其他用户 · 使用中')
      expect(card.text()).not.toContain('工作空间策略')
      expect(wrapper.find('[data-testid="request-shortcut-recovery"]').exists()).toBe(true)
      const apply = card.get<HTMLButtonElement>('button.primary-button')
      expect(apply.element.disabled).toBe(true)
      await apply.trigger('click')
      expect(wrapper.findComponent(WorkspaceRequestModal).exists()).toBe(false)
      expect(api.acquireLease).not.toHaveBeenCalled()
      wrapper.unmount()
    },
  )

  it('blocks an open request if its refreshed capacity falls to zero', async () => {
    const environment = { ...availablePool(), asset_list_enabled: true }
    const expectedEndAt = new Date(Date.now() + 60 * 60_000).toISOString()
    const blocked = occupiedPool({ asset_list_enabled: true })
    blocked.occupancy!.pool_details!.occupants[0]!.expected_end_at = expectedEndAt
    const getHospital = vi.fn()
      .mockResolvedValueOnce(detailWith(environment))
      .mockResolvedValueOnce(detailWith(blocked))
      .mockResolvedValueOnce(detailWith(environment))
    const api = apiWith(getHospital)
    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    await wrapper.get('.environment-card button.primary-button').trigger('click')
    const modal = wrapper.getComponent(WorkspaceRequestModal)
    const submit = () => modal.get<HTMLButtonElement>('button[type="submit"]')
    const capacity = () => modal.get('[data-testid="workspace-asset-capacity"]').text()
    await modal.get('textarea').setValue('处理报修')
    expect(capacity()).toBe('当前可申请 1 台 / 已配置 2 台')
    expect(submit().element.disabled).toBe(false)

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()
    expect(capacity()).toBe('当前可申请 0 台 / 已配置 2 台')
    expect(modal.text()).toContain('预计释放（仅供参考）')
    expect(modal.text()).toContain(formatApiDateTime(expectedEndAt))
    expect(submit().element.disabled).toBe(true)
    await modal.get('form').trigger('submit.prevent')
    expect(api.acquireLease).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()
    expect(capacity()).toBe('当前可申请 1 台 / 已配置 2 台')
    expect(modal.text()).not.toContain(formatApiDateTime(expectedEndAt))
    expect(submit().element.disabled).toBe(false)
    expect(modal.get('textarea').element.value).toBe('处理报修')
    wrapper.unmount()
  })

  it('shows confirmed pool users and separate unavailable reasons even with a disabled apply button', async () => {
    const environment = occupiedPool()
    environment.occupancy!.pool_details = {
      occupants: [
        { display_name: '运维甲', is_self: false, status: 'IN_USE' },
        { display_name: null, is_self: false, status: 'LEASED' },
        { display_name: null, is_self: true, status: 'DISCONNECTED' },
        { display_name: '运维乙', is_self: false, status: 'RELEASING' },
      ],
      unavailable: [
        { reason: 'OFFLINE', count: 1 },
        { reason: 'MAINTENANCE', count: 2 },
        { reason: 'REUSE_PENDING', count: 1 },
        { reason: 'UNKNOWN', count: 1 },
      ],
    }
    environment.occupancy!.capacity_total = 9
    environment.availability_summary!.capacity_total = 9
    environment.availability_summary!.capacity_unavailable = 9
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(vi.fn().mockResolvedValue(detailWith(environment))), user: operator, id: operatorHospital.id },
    })
    await flushPromises()

    const summary = wrapper.get('[data-testid="environment-occupancy-summary"]')
    expect(summary.text()).toContain('已确认可用 0/9')
    expect(summary.findAll('[aria-label="共享池当前占用"] li').map((item) => item.text())).toEqual([
      '运维甲 · 使用中', '其他用户 · 已申请，尚未连接', '你 · 已断开，租约仍保留', '运维乙 · 释放中',
    ])
    expect(summary.findAll('[aria-label="共享池其他不可用成员"] li').map((item) => item.text())).toEqual([
      '离线或未运行 1 台', '维护中 2 台', '待复用确认 1 台', '状态待确认 1 台',
    ])
    expect(summary.get('[data-testid="self-occupancy-sessions-link"]').attributes('href')).toBe('/sessions')
    expect(wrapper.get('button.primary-button').text()).toBe('当前占用')
    expect(wrapper.get('button.primary-button').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('does not infer an occupant from WORKSPACE_BUSY and clears the old list when a member becomes available', async () => {
    const occupied = occupiedPool()
    occupied.occupancy!.pool_details!.occupants[0]!.expected_end_at = new Date(Date.now() + 60 * 60_000).toISOString()
    const unavailable = occupiedPool()
    unavailable.occupancy!.pool_details!.occupants = []
    unavailable.occupancy!.pool_details!.unavailable.push({ reason: 'UNKNOWN', count: 1 })
    const available = availablePool()
    const getHospital = vi.fn()
      .mockResolvedValueOnce(detailWith(occupied))
      .mockResolvedValueOnce(detailWith(unavailable))
      .mockResolvedValueOnce(detailWith(available))
    const wrapper = mount(HospitalDetail, {
      props: { api: apiWith(getHospital), user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('运维甲')
    expect(wrapper.text()).toContain('预计释放（仅供参考）')

    const refresh = wrapper.get('[data-testid="refresh-hospital"]')
    await refresh.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('运维甲')
    expect(wrapper.text()).not.toContain('预计释放（仅供参考）')
    expect(wrapper.text()).toContain('状态待确认 1 台')
    expect(wrapper.get('button.primary-button').text()).toBe('暂无可申请资产')

    await refresh.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('运维甲')
    expect(wrapper.get('button.primary-button').text()).toBe('申请工作空间')
    expect(wrapper.get('button.primary-button').attributes('disabled')).toBeUndefined()
    expect(wrapper.findAll('[data-testid="refresh-hospital"]')).toHaveLength(1)
    wrapper.unmount()
  })

  it('reads the same environment after an explicit busy rejection without resubmitting', async () => {
    const initiallyAvailable = availablePool()
    let finishReadback!: (result: HospitalDetailsResponse) => void
    const getHospital = vi.fn()
      .mockResolvedValueOnce(detailWith(initiallyAvailable))
      .mockReturnValueOnce(new Promise<HospitalDetailsResponse>((resolve) => { finishReadback = resolve }))
      .mockRejectedValueOnce(new ApiError(503, 'SERVICE_UNAVAILABLE', 'not available'))
    const api = apiWith(getHospital)
    vi.mocked(api.acquireLease).mockRejectedValue(new ApiError(409, 'WORKSPACE_BUSY', 'busy'))
    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    await wrapper.get('button.primary-button').trigger('click')
    const modal = wrapper.getComponent(WorkspaceRequestModal)
    await modal.get('textarea').setValue('处理报修')
    await modal.get('form').trigger('submit.prevent')
    await flushPromises()

    const readback = () => modal.get('[data-testid="request-occupancy-readback"]')
    expect(readback().text()).toContain('正在刷新占用情况')
    expect(getHospital.mock.calls).toEqual([[operatorHospital.id], [operatorHospital.id]])
    expect(vi.mocked(api.acquireLease).mock.calls[0]?.[0]).toBe(initiallyAvailable.id)

    const occupied = occupiedPool()
    const expectedEndAt = new Date(Date.now() + 60 * 60_000).toISOString()
    occupied.occupancy!.pool_details!.occupants[0]!.expected_end_at = expectedEndAt
    finishReadback(detailWith(occupied))
    await flushPromises()
    expect(readback().text()).toContain('运维甲 · 使用中')
    expect(readback().text()).toContain('预计释放（仅供参考）')
    expect(readback().text()).toContain(formatApiDateTime(expectedEndAt))
    expect(wrapper.get('[data-environment-id] [data-testid="environment-occupancy-summary"]').text()).toContain('运维甲')
    expect(modal.find('[data-testid="copy-workspace-report"]').exists()).toBe(true)
    expect(modal.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await modal.get('form').trigger('submit.prevent')
    expect(api.acquireLease).toHaveBeenCalledOnce()

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()
    expect(readback().text()).toContain('暂无法确认当前占用')
    expect(wrapper.text()).not.toContain('运维甲')
    expect(wrapper.text()).not.toContain(formatApiDateTime(expectedEndAt))
    wrapper.unmount()
  })

  it.each(['request superseded', 'account changed', 'hidden environment', 'member released'] as const)(
    'does not show names from busy readback when %s',
    async (change) => {
      const initiallyAvailable = availablePool()
      const visible = detailWith(initiallyAvailable)
      let finishReadback!: (result: HospitalDetailsResponse) => void
      const getHospital = vi.fn()
        .mockResolvedValueOnce(visible)
        .mockReturnValueOnce(new Promise<HospitalDetailsResponse>((resolve) => { finishReadback = resolve }))
        .mockResolvedValue(visible)
      const api = apiWith(getHospital)
      vi.mocked(api.acquireLease).mockRejectedValue(new ApiError(409, 'WORKSPACE_BUSY', 'busy'))
      const wrapper = mount(HospitalDetail, {
        props: { api, user: operator, id: operatorHospital.id },
      })
      await flushPromises()
      await wrapper.get('button.primary-button').trigger('click')
      const modal = wrapper.getComponent(WorkspaceRequestModal)
      await modal.get('textarea').setValue('处理报修')
      await modal.get('form').trigger('submit.prevent')
      await flushPromises()

      if (change === 'request superseded') {
        await modal.get('button.icon-button').trigger('click')
        await wrapper.get('button.primary-button').trigger('click')
        finishReadback(detailWith(occupiedPool()))
      } else if (change === 'account changed') {
        await wrapper.setProps({ user: { ...operator, id: 'other-operator-redacted' } })
        finishReadback(detailWith(occupiedPool()))
      } else if (change === 'member released') {
        finishReadback(visible)
      } else {
        finishReadback(detailWith(occupiedPool({ status: 'DISABLED' })))
      }
      await flushPromises()

      expect(wrapper.text()).not.toContain('运维甲')
      expect(api.acquireLease).toHaveBeenCalledOnce()
      if (change === 'account changed') {
        expect(wrapper.findComponent(WorkspaceRequestModal).exists()).toBe(false)
      } else if (change === 'request superseded') {
        expect(wrapper.getComponent(WorkspaceRequestModal).find('[data-testid="request-occupancy-readback"]').exists()).toBe(false)
      } else {
        const readback = modal.get('[data-testid="request-occupancy-readback"]')
        expect(readback.text()).toContain(change === 'member released' ? '当前已有可用工作空间' : '暂无法确认当前占用')
      }
      wrapper.unmount()
    },
  )

  it('shows CHECK_FAILED from the summary while keeping the refreshable request action', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
          availability_message: '工作空间状态检查失败，请稍后重试。',
          availability_summary: {
            schema_version: 1 as const,
            state: 'CHECK_FAILED' as const,
            observation_state: 'CHECK_FAILED' as const,
            reason_codes: ['INSTANCE_PROXMOX_ERROR'],
            capacity_confirmed_available: 0,
            capacity_unknown: 1,
            capacity_unavailable: 0,
            capacity_total: 1,
            capacity_state: 'UNKNOWN' as const,
            last_success_at: null,
            last_attempt_at: '2026-09-12T06:00:00Z',
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const card = wrapper.get('.environment-card')
    expect(card.get('[data-testid="environment-runtime-status"]').text()).toContain(
      '检查失败',
    )
    expect(card.text()).toContain('工作空间状态检查失败，请稍后重试。')
    expect(card.text()).not.toContain('VM_EXTERNAL_STATUS_UNSAFE')
    const button = card.get('button.primary-button')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(button.text()).toContain('申请时自动刷新状态')

    await button.trigger('click')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(true)
  })

  it('opens the request modal when application-time refresh is required', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
          availability_message: '工作空间状态待确认，请稍后重试。',
          availability_summary: {
            schema_version: 1 as const,
            state: 'PENDING_UPDATE' as const,
            observation_state: 'PENDING_UPDATE' as const,
            reason_codes: ['INSTANCE_PROXMOX_STALE'],
            capacity_confirmed_available: 0,
            capacity_unknown: 1,
            capacity_unavailable: 0,
            capacity_total: 1,
            capacity_state: 'UNKNOWN' as const,
            last_success_at: null,
            last_attempt_at: null,
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="environment-runtime-status"]').text()).toContain(
      '待更新',
    )
    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(button.text()).toContain('申请时自动刷新状态')

    await button.trigger('click')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(true)
  })

  it('keeps the VM status reason visible and disables requests when exactly zero assets are eligible', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
          availability_message: 'VM 当前未处于运行状态。',
          availability_summary: {
            schema_version: 1 as const,
            state: 'NOT_RUNNING' as const,
            observation_state: 'NOT_RUNNING' as const,
            reason_codes: ['INSTANCE_PROXMOX_NOT_RUNNING'],
            capacity_confirmed_available: 0,
            capacity_unknown: 0,
            capacity_unavailable: 1,
            capacity_total: 1,
            capacity_state: 'EXACT' as const,
            last_success_at: '2026-09-12T06:00:00Z',
            last_attempt_at: '2026-09-12T06:00:00Z',
          },
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const card = wrapper.get('.environment-card')
    expect(card.get('[data-testid="environment-runtime-status"]').text()).toContain(
      '确定不可用',
    )
    expect(card.text()).toContain('VM 当前未处于运行状态。')
    expect(card.text()).not.toContain('VM_EXTERNAL_STATUS_UNSAFE')
    const button = card.get('button.primary-button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text()).toBe('暂无可申请资产')
    await button.trigger('click')
    expect(wrapper.findComponent(WorkspaceRequestModal).exists()).toBe(false)
    wrapper.unmount()
  })

  it('allows an application when a stopped asset can be woken', async () => {
    const environment = availablePool()
    environment.asset_list_enabled = true
    environment.availability_summary = {
      ...environment.availability_summary!,
      state: 'WAKEABLE',
      capacity_confirmed_available: 0,
      capacity_wakeable: 1,
    }
    const api = apiWith(vi.fn().mockResolvedValue(detailWith(environment)))
    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()

    const card = wrapper.get('.environment-card')
    expect(card.get('[data-testid="workspace-asset-capacity"]').text()).toContain('1 台需启动')
    const apply = card.get<HTMLButtonElement>('button.primary-button')
    expect(apply.element.disabled).toBe(false)
    await apply.trigger('click')
    const modal = wrapper.getComponent(WorkspaceRequestModal)
    await modal.get('textarea').setValue('处理报修')
    expect(modal.get<HTMLButtonElement>('button[type="submit"]').element.disabled).toBe(false)
    wrapper.unmount()
  })

  it('keeps the request disabled when the workspace VM is offline', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_OFFLINE',
          availability_message: '当前工作空间暂不可用，请稍后重试。',
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text()).toBe('暂不可用')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it('keeps the request disabled when the workspace is busy', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'WORKSPACE_BUSY',
          availability_message: '当前没有可用工作空间，请稍后重试。',
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it('keeps disabled environments closed even when their external state is unsafe', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          status: 'DISABLED' as const,
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text()).toBe('暂不可用')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it.each([
    {
      scenario: 'configuration errors',
      workspacePolicy: 'DEDICATED' as const,
      errorCode: 'WORKSPACE_INCOMPATIBLE',
      message: '当前工作空间配置暂不可用，请联系管理员。',
    },
    {
      scenario: 'a shared pool without a safe member',
      workspacePolicy: 'POOL' as const,
      errorCode: 'WORKSPACE_POOL_COMPATIBILITY_UNAVAILABLE',
      message: '当前共享池配置暂不可用，请联系管理员。',
    },
  ])(
    'keeps the request disabled for $scenario',
    async ({ workspacePolicy, errorCode, message }) => {
      const getHospital = vi.fn().mockResolvedValue({
        ...operatorHospital,
        remote_environments: [
          {
            ...operatorHospital.remote_environments[0],
            workspace_policy: workspacePolicy,
            computed_state: 'CONFIGURATION_ERROR' as const,
            requestable: false,
            availability_error_code: errorCode,
            availability_message: message,
          },
        ],
      })
      const wrapper = mount(HospitalDetail, {
        props: {
          api: apiWith(getHospital),
          user: operator,
          id: operatorHospital.id,
        },
      })
      await flushPromises()

      const button = wrapper.get('button.primary-button')
      expect(button.attributes('disabled')).toBeDefined()
      expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    },
  )

  it('keeps requestable environments available for the existing request flow', async () => {
    const getHospital = vi.fn().mockResolvedValue(operatorHospital)
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(button.text()).toBe('申请工作空间')
  })

  it.each([
    {
      scenario: 'an unknown availability error',
      availability_error_code: 'UNRECOGNIZED_AVAILABILITY_ERROR',
    },
    {
      scenario: 'a missing availability error contract',
      availability_error_code: null,
    },
  ])(
    'fails closed for $scenario even when computed state is UNAVAILABLE',
    async ({ availability_error_code }) => {
      const getHospital = vi.fn().mockResolvedValue({
        ...operatorHospital,
        remote_environments: [
          {
            ...operatorHospital.remote_environments[0],
            computed_state: 'UNAVAILABLE' as const,
            requestable: false,
            availability_error_code,
          },
        ],
      })
      const wrapper = mount(HospitalDetail, {
        props: {
          api: apiWith(getHospital),
          user: operator,
          id: operatorHospital.id,
        },
      })
      await flushPromises()

      const button = wrapper.get('button.primary-button')
      expect(button.attributes('disabled')).toBeDefined()
      expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    },
  )

  it('fails closed when the backend omits the requestability contract', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: undefined,
        },
      ],
    })
    const wrapper = mount(HospitalDetail, {
      props: {
        api: apiWith(getHospital),
        user: operator,
        id: operatorHospital.id,
      },
    })
    await flushPromises()

    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text()).toBe('状态待确认')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it('keeps an application-time refresh 409 visible without claiming success', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          computed_state: 'UNAVAILABLE' as const,
          requestable: false,
          availability_error_code: 'VM_EXTERNAL_STATUS_UNSAFE',
          availability_message: '工作空间状态待确认，请稍后重试。',
        },
      ],
    })
    const api = apiWith(getHospital)
    const acquireLease = vi
      .fn()
      .mockRejectedValue(
        new ApiError(409, 'VM_EXTERNAL_STATUS_UNSAFE', 'unsafe'),
      )
    api.acquireLease = acquireLease
    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="environment-runtime-status"]').text()).toContain(
      '状态待确认',
    )
    expect(
      wrapper.get('button.primary-button').attributes('disabled'),
    ).toBeUndefined()
    expect(wrapper.get('button.primary-button').text()).toContain(
      '申请时自动刷新状态',
    )

    await wrapper.get('button.primary-button').trigger('click')
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('.workspace-request-modal form').trigger('submit')
    await flushPromises()

    expect(acquireLease).toHaveBeenCalledOnce()
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(true)
    expect(
      wrapper.get('[data-testid="workspace-connection-failure"]').text(),
    ).toBe('工作空间外部状态未通过安全检查，暂时无法申请。')
    expect(api.openBrowserHandoff).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('工作空间已在新标签页打开')
  })

  it('unmounts the request modal in the parent and shows a handoff notice', async () => {
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(operatorHospital)
      .mockResolvedValueOnce(operatorHospital)
    const api = apiWith(getHospital)
    api.listWorkspaceInstances = vi
      .fn()
      .mockResolvedValue([
        { id: 'workspace-redacted-operator', status: 'AVAILABLE' },
      ])
    api.acquireLease = vi.fn().mockResolvedValue({
      id: '1045cdaf-adc2-4b16-8943-de75330e08a1',
      workspace_instance_id: 'workspace-redacted-operator',
      remote_environment_id: 'environment-redacted-operator',
      user_id: operator.id,
      status: 'LEASED',
      reason: '脱敏验证',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: null,
      release_reason: null,
      version: 1,
    })
    api.launchLease = vi.fn().mockResolvedValue({
      lease_id: '1045cdaf-adc2-4b16-8943-de75330e08a1',
      workspace_instance_id: 'workspace-redacted-operator',
      launch_reference: 'opaque-launch-redacted',
      status: 'CONNECTED',
      expires_at: '2026-08-11T01:05:00Z',
    })
    api.redeemBrowserLaunch = vi.fn().mockResolvedValue(undefined)
    api.openBrowserHandoff = vi.fn().mockReturnValue({ closed: false })

    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    await wrapper
      .findAll('button.primary-button')
      .find((button) => button.text() === '申请工作空间')!
      .trigger('click')
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('.workspace-request-modal form').trigger('submit')
    await flushPromises()

    expect(api.openBrowserHandoff).toHaveBeenCalledOnce()
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    expect(wrapper.get('.environment-card [role="status"]').text()).toContain(
      '工作空间已在新标签页打开',
    )
  })

  it('keeps the acquired lease and retries connection without acquiring again', async () => {
    const getHospital = vi.fn().mockResolvedValue(operatorHospital)
    const api = apiWith(getHospital)
    api.listWorkspaceInstances = vi
      .fn()
      .mockResolvedValue([
        { id: 'workspace-redacted-operator', status: 'AVAILABLE' },
      ])
    api.acquireLease = vi.fn().mockResolvedValue({
      id: '1045cdaf-adc2-4b16-8943-de75330e08a1',
      workspace_instance_id: 'workspace-redacted-operator',
      remote_environment_id: 'environment-redacted-operator',
      user_id: operator.id,
      status: 'LEASED',
      reason: '脱敏验证',
      ticket_no: null,
      started_at: '2026-08-11T01:00:00Z',
      expected_end_at: '2026-08-11T05:00:00Z',
      last_activity_at: null,
      released_at: null,
      release_reason: null,
      version: 1,
    })
    api.launchLease = vi
      .fn()
      .mockRejectedValueOnce(new Error('transient handoff'))
      .mockResolvedValueOnce({
        lease_id: '1045cdaf-adc2-4b16-8943-de75330e08a1',
        workspace_instance_id: 'workspace-redacted-operator',
        launch_reference: 'opaque-launch-redacted',
        status: 'CONNECTED',
        expires_at: '2026-08-11T01:05:00Z',
      })
    api.redeemBrowserLaunch = vi.fn().mockResolvedValue(undefined)
    api.openBrowserHandoff = vi.fn().mockReturnValue({ closed: false })

    const wrapper = mount(HospitalDetail, {
      props: { api, user: operator, id: operatorHospital.id },
    })
    await flushPromises()
    await wrapper
      .findAll('button.primary-button')
      .find((button) => button.text() === '申请工作空间')!
      .trigger('click')
    await wrapper.get('textarea').setValue('脱敏验证')
    await wrapper.get('.workspace-request-modal form').trigger('submit')
    await flushPromises()

    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('租约已保留')
    expect(
      wrapper.find('[data-testid="workspace-connection-failure"]').exists(),
    ).toBe(true)
    await wrapper.get('.workspace-request-modal form').trigger('submit')
    await flushPromises()

    expect(api.acquireLease).toHaveBeenCalledOnce()
    expect(api.launchLease).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
  })

  it('opens the standard form only for the exact, freshly eligible environment', async () => {
    const first = operatorHospital.remote_environments[0]!
    const requested = {
      ...first,
      id: 'same-name-environment',
      hospital_id: operatorHospital.id,
    }
    const getHospital = vi.fn().mockResolvedValue({
      ...operatorHospital,
      remote_environments: [first, requested],
    })
    const api = apiWith(getHospital)
    const wrapper = mount(HospitalDetail, {
      attachTo: document.body,
      props: {
        api,
        user: operator,
        id: operatorHospital.id,
        initialEnvironmentId: requested.id,
      },
    })
    await flushPromises()

    expect(getHospital).toHaveBeenCalledExactlyOnceWith(operatorHospital.id)
    expect(
      wrapper.getComponent(WorkspaceRequestModal).props('environment').id,
    ).toBe(requested.id)
    expect(api.acquireLease).not.toHaveBeenCalled()
    const modal = wrapper.get('.workspace-request-modal')
    expect(modal.text()).toContain('到期后会断开远程桌面并释放租约')
    const cancel = modal
      .findAll('button')
      .find((button) => button.text() === '取消')!
    await cancel.trigger('click')
    await flushPromises()
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    expect(document.activeElement).toBe(
      wrapper.get(
        '[data-environment-id="same-name-environment"] button.primary-button',
      ).element,
    )
    const card = wrapper.get('[data-environment-id="same-name-environment"]')
    const guide = card.get('[data-testid="workspace-request-guidance"]')
    expect(guide.text()).toBe('时长 30 分钟–8 小时')
    expect(card.get('[data-testid="workspace-asset-capacity"]').text()).toContain('当前可申请 待确认')
    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each([
    {
      name: 'disabled',
      environment: { status: 'DISABLED' as const, requestable: false },
      message: '该环境当前未启用，暂不可申请。',
    },
    {
      name: 'busy',
      environment: {
        requestable: false,
        availability_error_code: 'WORKSPACE_BUSY',
      },
      message: '工作空间当前占用，请稍后再试。',
    },
    {
      name: 'unconfirmed',
      environment: { requestable: undefined },
      message: '当前暂不可申请：状态待确认。',
    },
  ])(
    'never opens the request modal for a $name environment',
    async ({ environment, message }) => {
      const target = {
        ...operatorHospital.remote_environments[0]!,
        ...environment,
      }
      const api = apiWith(
        vi.fn().mockResolvedValue({
          ...operatorHospital,
          remote_environments: [target],
        }),
      )
      const wrapper = mount(HospitalDetail, {
        props: {
          api,
          user: operator,
          id: operatorHospital.id,
          initialEnvironmentId: target.id,
        },
      })
      await flushPromises()
      const recovery = wrapper.get('[data-testid="request-shortcut-recovery"]')
      expect(recovery.text()).toContain(message)
      expect(recovery.get('[data-testid="request-shortcut-directory"]').text()).toContain('回目录重新选择')
      expect(recovery.get('[data-testid="request-shortcut-history"]').text()).toContain('查看本人会话历史')
      expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
      expect(api.acquireLease).not.toHaveBeenCalled()
      wrapper.unmount()
    },
  )

  it('does not substitute an environment or retain a shortcut after access changes', async () => {
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(operatorHospital)
      .mockRejectedValueOnce(new ApiError(403, 'FORBIDDEN', 'denied'))
    const api = apiWith(getHospital)
    const wrapper = mount(HospitalDetail, {
      props: {
        api,
        user: operator,
        id: operatorHospital.id,
        initialEnvironmentId: 'no-longer-visible',
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('未在当前可见配置中找到该环境')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    await wrapper.setProps({ user: { ...operator, id: 'another-owner' } })
    await flushPromises()
    expect(wrapper.text()).toContain('无权查看该医院')
    expect(wrapper.text()).not.toContain(operatorHospital.name)
    const recovery = wrapper.get('[data-testid="request-shortcut-recovery"]')
    expect(recovery.text()).toContain('当前账号无权查看原医院')
    await recovery.get('[data-testid="request-shortcut-history"]').trigger('click')
    expect(window.location.pathname).toBe('/sessions')
    expect(window.location.search).toBe('?section=history')
    expect(api.acquireLease).not.toHaveBeenCalled()
    wrapper.unmount()
    window.history.replaceState({}, '', '/')
  })

  it('offers recovery without guessing when the original hospital is missing', async () => {
    const api = apiWith(vi.fn().mockRejectedValue(new ApiError(404, 'HOSPITAL_NOT_FOUND', 'private details')))
    const wrapper = mount(HospitalDetail, {
      props: {
        api,
        user: operator,
        id: operatorHospital.id,
        initialEnvironmentId: operatorHospital.remote_environments[0]?.id,
      },
    })
    await flushPromises()

    const recovery = wrapper.get('[data-testid="request-shortcut-recovery"]')
    expect(recovery.text()).toContain('当前可见目录中找不到原医院')
    expect(wrapper.text()).not.toContain('private details')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(false)
    await recovery.get('[data-testid="request-shortcut-directory"]').trigger('click')
    expect(window.location.pathname).toBe('/')
    expect(api.acquireLease).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
