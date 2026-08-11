import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { PlatformApi } from '@/api/platform'

import HospitalDetail from './HospitalDetail.vue'

const admin = {
  id: 'admin-redacted',
  name: '脱敏管理员',
  role: 'ADMIN' as const,
  status: 'ACTIVE' as const,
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
    createRemoteEnvironment: vi.fn(),
    updateRemoteEnvironment: vi.fn(),
    listWorkspaceInstances: vi.fn().mockResolvedValue([]),
    acquireLease: vi.fn(),
    listMyLeases: vi.fn().mockResolvedValue([]),
    renewLease: vi.fn(),
    releaseLease: vi.fn(),
    launchLease: vi.fn(),
    redeemBrowserLaunch: vi.fn(),
    reconnectBrowserSession: vi.fn(),
    openBrowserHandoff: vi.fn(),
  }
}

describe('HospitalDetail', () => {
  it('shows readonly master data, admin configuration, and only sensitive statuses', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-1',
      external_hospital_id: 'external-redacted-1',
      feishu_record_id: 'record-redacted-1',
      name: '脱敏医院-一',
      region: '测试区域',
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

    await wrapper.get('button.primary-button').trigger('click')
    expect(wrapper.text()).toContain('新建远程环境')
    expect(wrapper.text()).toContain('只维护运维扩展元数据')
  })

  it('surfaces a backend contract gap instead of claiming configuration success', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-2',
      external_hospital_id: 'external-redacted-2',
      feishu_record_id: null,
      name: '脱敏医院-二',
      region: null,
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

  it('does not send hospital_id when updating an existing environment', async () => {
    const getHospital = vi.fn().mockResolvedValue({
      id: 'hospital-redacted-3',
      external_hospital_id: 'external-redacted-3',
      feishu_record_id: null,
      name: '脱敏医院-三',
      region: null,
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
})
