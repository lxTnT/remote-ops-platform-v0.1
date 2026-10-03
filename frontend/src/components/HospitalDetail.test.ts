import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type PlatformApi } from '@/api/platform'

import HospitalDetail from './HospitalDetail.vue'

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

function apiWith(detail: PlatformApi['getHospital']): PlatformApi {
  return {
    getCurrentUser: vi.fn(),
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
  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: false,
    })
  })

  it('shows readonly master data, admin configuration, and only sensitive statuses', async () => {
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
    expect(wrapper.text()).toContain('已配置')
    expect(wrapper.text()).toContain('未配置')
    expect(wrapper.text()).toContain('待后端返回')
    expect(wrapper.text()).toContain('VPN 入口')
    expect(wrapper.text()).toContain('堡垒机 URL（仅状态）')
    expect(wrapper.text()).not.toContain('password-redacted')
    expect(wrapper.text()).not.toContain('token-redacted')
    expect(wrapper.find('input').exists()).toBe(false)
    expect(
      wrapper
        .findAll('.detail-grid > .panel')[0]
        ?.attributes('aria-labelledby'),
    ).toBe('environment-title')

    await wrapper.get('button.primary-button').trigger('click')
    expect(wrapper.text()).toContain('新建远程环境')
    expect(wrapper.text()).toContain('只维护运维扩展元数据')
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
    expect(wrapper.text()).toContain('最近成功刷新')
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

  it('does not let an older detail refresh overwrite a saved environment', async () => {
    let resolveRefresh: ((value: unknown) => void) | undefined
    const oldDetail = {
      ...operatorHospital,
      remote_environments: [
        {
          ...operatorHospital.remote_environments[0],
          name: '旧环境名称',
        },
      ],
    }
    const pendingRefresh = new Promise((resolve) => {
      resolveRefresh = resolve
    })
    const getHospital = vi
      .fn()
      .mockResolvedValueOnce(oldDetail)
      .mockReturnValueOnce(pendingRefresh)
    const updateRemoteEnvironment = vi.fn().mockResolvedValue({
      ...oldDetail.remote_environments[0],
      name: '保存后的环境名称',
    })
    const api = apiWith(getHospital)
    api.updateRemoteEnvironment = updateRemoteEnvironment
    const wrapper = mount(HospitalDetail, {
      props: { api, user: admin, id: operatorHospital.id },
    })
    await flushPromises()

    await wrapper.get('[data-testid="refresh-hospital"]').trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '编辑扩展配置')
      ?.trigger('click')
    await wrapper.get('input').setValue('保存后的环境名称')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    resolveRefresh?.(oldDetail)
    await flushPromises()
    expect(wrapper.text()).toContain('保存后的环境名称')
    expect(wrapper.text()).not.toContain('旧环境名称')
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

    expect(wrapper.text()).toContain('远程环境数据待后端契约')
    expect(wrapper.text()).not.toContain('暂无远程环境')
    expect(
      wrapper.find('button.primary-button').attributes('disabled'),
    ).toBeDefined()
  })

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
    expect(
      wrapper.get('[data-testid="environment-availability-code"]').text(),
    ).toBe('状态码：VM_EXTERNAL_STATUS_UNSAFE')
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
    expect(summary.text()).toContain('预计结束（仅供参考）')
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
  })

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
    expect(card.find('.card-topline .source-state').text()).toContain(
      '检查失败',
    )
    expect(card.text()).toContain('工作空间状态检查失败，请稍后重试。')
    expect(card.text()).toContain('状态码：VM_EXTERNAL_STATUS_UNSAFE')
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

    expect(wrapper.get('.card-topline .source-state').text()).toContain(
      '待更新',
    )
    const button = wrapper.get('button.primary-button')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(button.text()).toContain('申请时自动刷新状态')

    await button.trigger('click')
    expect(wrapper.find('.workspace-request-modal').exists()).toBe(true)
  })

  it('shows fresh NOT_RUNNING from the summary and keeps its reason with refreshable action', async () => {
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
    expect(card.find('.card-topline .source-state').text()).toContain(
      '确定不可用',
    )
    expect(card.text()).toContain('VM 当前未处于运行状态。')
    expect(card.text()).toContain('状态码：VM_EXTERNAL_STATUS_UNSAFE')
    const button = card.get('button.primary-button')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(button.text()).toContain('申请时自动刷新状态')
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

    expect(wrapper.get('.card-topline .source-state').text()).toContain(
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

  it('does not send hospital_id when updating an existing environment', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-3',
      external_hospital_id: 'external-redacted-3',
      feishu_record_id: null,
      name: '脱敏医院-三',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED',
      source_updated_at: null,
      last_synced_at: null,
      remote_environments: [
        {
          id: 'environment-redacted-3',
          name: '脱敏环境-生产',
          environment_type: 'PRODUCTION',
          vpn_vendor: '脱敏厂商',
          vpn_auth_type: '人工认证',
          workspace_policy: 'DEDICATED',
          status: 'ENABLED',
          instructions: null,
          vpn_entry_configured: false,
          bastion_configured: false,
          credential_configured: false,
        },
      ],
    })
    const updateRemoteEnvironment = vi.fn().mockResolvedValue({
      id: 'environment-redacted-3',
      name: '修改后的环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: '脱敏厂商',
      vpn_auth_type: '人工认证',
      workspace_policy: 'DEDICATED',
      status: 'ENABLED',
      instructions: null,
      vpn_entry_configured: false,
      bastion_configured: false,
      credential_configured: false,
    })
    const api = apiWith(getHospital)
    api.listWorkspaceInstances = vi
      .fn()
      .mockResolvedValue([
        { id: 'workspace-redacted-operator', status: 'AVAILABLE' },
      ])
    api.updateRemoteEnvironment = updateRemoteEnvironment
    const wrapper = mount(HospitalDetail, {
      props: {
        api,
        user: admin,
        id: 'hospital-redacted-3',
      },
    })
    await flushPromises()

    await wrapper.get('button.secondary-button').trigger('click')
    await wrapper.get('input').setValue('修改后的环境')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(updateRemoteEnvironment).toHaveBeenCalledOnce()
    const [, payload] = updateRemoteEnvironment.mock.calls[0]
    expect(payload).not.toHaveProperty('hospital_id')
    expect(payload).toMatchObject({ name: '修改后的环境' })
  })

  it('requires a controlled pool selector for POOL environments', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-pool',
      external_hospital_id: 'external-redacted-pool',
      feishu_record_id: null,
      name: '脱敏医院-共享池',
      source_status: 'ACTIVE',
      enabled: true,
      remote_status: 'ENABLED',
      source_updated_at: null,
      last_synced_at: null,
      remote_environments: [],
    })
    const createRemoteEnvironment = vi.fn().mockResolvedValue({
      id: 'environment-redacted-pool',
      name: '共享环境',
      environment_type: 'PRODUCTION',
      vpn_vendor: null,
      vpn_auth_type: null,
      workspace_policy: 'POOL',
      workspace_pool_id: 'pool-redacted',
      status: 'CONFIGURING',
      instructions: null,
    })
    const api = apiWith(getHospital)
    api.listWorkspacePools = vi.fn().mockResolvedValue([
      {
        id: 'pool-redacted',
        name: '脱敏共享池',
        pool_type: 'SHARED',
        enabled: true,
        compatibility_configured: true,
        member_count: 1,
        ready_member_count: 1,
      },
    ])
    api.createRemoteEnvironment = createRemoteEnvironment
    const wrapper = mount(HospitalDetail, {
      props: {
        api,
        user: admin,
        id: 'hospital-redacted-pool',
      },
    })
    await flushPromises()

    await wrapper.get('button.primary-button').trigger('click')
    await wrapper.get('input').setValue('共享环境')
    await wrapper.get('[data-testid="environment-policy"]').setValue('POOL')
    expect(wrapper.get('[data-testid="environment-pool"]').text()).toContain(
      '脱敏共享池',
    )
    await wrapper
      .get('[data-testid="environment-pool"]')
      .setValue('pool-redacted')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(createRemoteEnvironment).toHaveBeenCalledWith(
      expect.objectContaining({
        hospital_id: 'hospital-redacted-pool',
        workspace_policy: 'POOL',
        workspace_pool_id: 'pool-redacted',
      }),
    )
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
      id: 'lease-redacted-operator',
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
      lease_id: 'lease-redacted-operator',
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
    expect(wrapper.find('[role="status"]').text()).toContain(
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
      id: 'lease-redacted-operator',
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
        lease_id: 'lease-redacted-operator',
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
})
