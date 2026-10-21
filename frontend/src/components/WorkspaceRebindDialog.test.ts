import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  type PlatformApi,
  type WorkspaceBinding,
  type WorkspaceBindingRecord,
  type WorkspaceInstanceAdmin,
  type WorkspaceRebindOptions,
} from '@/api/platform'
import WorkspaceRebindDialog from './WorkspaceRebindDialog.vue'

const instance = {
  id: 'c3-instance',
  workspace_instance_id: 'c3-instance',
  pool_id: null,
  dedicated_environment_id: 'same-environment',
  assignment_type: 'DEDICATED',
  vm_name: '业务名称保持',
  status: 'MAINTENANCE',
  reuse_status: 'CLEANUP_REQUIRED',
  reuse_verified_at: null,
  last_heartbeat_at: null,
  compatibility_configured: false,
  proxmox_configured: true,
  vm_ip_configured: false,
  guacamole_configured: true,
  proxmox_status: 'RUNNING',
  proxmox_status_reason: 'binding_changed',
  proxmox_last_synced_at: null,
  proxmox_last_error_at: null,
  proxmox_last_error_code: null,
  proxmox_node: 'old-node',
  proxmox_vm_id: 101,
  vm_ip: null,
  guacamole_connection_id: 'old-cid',
  compatibility_key: null,
  compatibility_marker: 'UNCONFIGURED',
} as WorkspaceInstanceAdmin
const target = {
  proxmox_node: 'prepared-node',
  proxmox_vm_id: 202,
  vm_name: '已准备目标',
  guacamole_connection_id: 'prepared-cid',
  pve_selection_marker: 'b'.repeat(64),
}
const options: WorkspaceRebindOptions = {
  current: instance,
  expected_binding_marker: 'a'.repeat(64),
  source_version_marker: '11111111-2222-4333-8444-555555555555',
  availability: 'AVAILABLE',
  reason: null,
  items: [target],
  offset: 0,
  limit: 50,
  total: 1,
}
const binding = {
  proxmox_node: instance.proxmox_node,
  proxmox_vm_id: instance.proxmox_vm_id,
  guacamole_connection_id: instance.guacamole_connection_id,
  pool_id: null,
  dedicated_environment_id: instance.dedicated_environment_id,
  compatibility_key: null,
  vm_name: instance.vm_name,
  registration_source_marker: options.source_version_marker,
  observation_binding_revision: 0,
} as WorkspaceBinding
const record: WorkspaceBindingRecord = {
  id: 'record',
  actor_user_id: 'admin',
  actor_name: '管理员',
  occurred_at: '2026-10-21T08:00:00Z',
  reason: 'RESOURCE_REPLACEMENT',
  before: binding,
  after: {
    ...binding,
    ...target,
    vm_name: instance.vm_name,
    observation_binding_revision: 1,
  },
}
function api(overrides: Partial<PlatformApi> = {}): PlatformApi {
  return {
    getWorkspaceRebindOptions: vi.fn().mockResolvedValue(options),
    getWorkspaceBindingHistory: vi
      .fn()
      .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 }),
    rebindWorkspaceInstance: vi.fn().mockResolvedValue({
      current: { ...instance, ...target, vm_name: instance.vm_name },
      record,
      idempotent_replay: false,
    }),
    ...overrides,
  } as unknown as PlatformApi
}
const mounted: Array<ReturnType<typeof mount>> = []
function render(
  client: PlatformApi,
  initialTab: 'replace' | 'history' = 'replace',
) {
  const wrapper = mount(WorkspaceRebindDialog, {
    props: { api: client, instance, initialTab },
    attachTo: document.body,
  })
  mounted.push(wrapper)
  return wrapper
}
afterEach(() => {
  mounted.splice(0).forEach((x) => x.unmount())
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('C3 prepared-target replacement', () => {
  it('loads and retries the same command with getRandomValues but no randomUUID', async () => {
    const originalCrypto = globalThis.crypto
    const getRandomValues = vi.fn((bytes: Uint8Array<ArrayBuffer>) =>
      originalCrypto.getRandomValues(bytes),
    )
    vi.stubGlobal('crypto', { getRandomValues })
    const client = api({
      rebindWorkspaceInstance: vi
        .fn()
        .mockRejectedValueOnce(new Error('unconfirmed result'))
        .mockResolvedValue({
          current: instance,
          record,
          idempotent_replay: true,
        }),
    })
    const wrapper = render(client)
    await flushPromises()
    expect(client.getWorkspaceRebindOptions).toHaveBeenCalledTimes(1)
    await wrapper.get('select').setValue('prepared-cid')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect((wrapper.get('select').element as HTMLSelectElement).value).toBe(
      'prepared-cid',
    )
    expect((wrapper.get('input').element as HTMLInputElement).checked).toBe(
      true,
    )
    expect(wrapper.text()).toContain('保留本次选择')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const calls = vi.mocked(client.rebindWorkspaceInstance!).mock.calls
    expect(calls).toHaveLength(2)
    expect(calls[1]?.[1]).toEqual(calls[0]?.[1])
    expect(calls[0]?.[1].idempotency_key).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    )
    expect(getRandomValues.mock.calls.length).toBeGreaterThanOrEqual(3)
    expect(wrapper.text()).toContain('原记录不代表当前就绪')
  })
  it('requires difference confirmation and posts only the fixed command', async () => {
    const client = api()
    const wrapper = render(client)
    await flushPromises()
    expect(wrapper.text()).toContain('原专属环境')
    expect(
      wrapper.get('button[type="submit"]').attributes('disabled'),
    ).toBeDefined()
    await wrapper.get('select').setValue('prepared-cid')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(client.rebindWorkspaceInstance).toHaveBeenCalledTimes(1)
    const [, input] = vi.mocked(client.rebindWorkspaceInstance!).mock.calls[0]!
    expect(Object.keys(input).sort()).toEqual(
      [
        'idempotency_key',
        'expected_binding_marker',
        'rdp_source_version_marker',
        'pve_selection_marker',
        'proxmox_node',
        'proxmox_vm_id',
        'guacamole_connection_id',
      ].sort(),
    )
    expect(input.proxmox_vm_id).toBe(202)
    expect(wrapper.text()).toContain('已更换绑定，保持维护状态')
    expect(wrapper.emitted('updated')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('连接已验证')
  })
  it('keeps selection and the exact idempotency key after an unconfirmed result', async () => {
    const client = api({
      rebindWorkspaceInstance: vi
        .fn()
        .mockRejectedValueOnce(new Error('raw provider URL must not render'))
        .mockResolvedValue({
          current: instance,
          record,
          idempotent_replay: true,
        }),
    })
    const wrapper = render(client)
    await flushPromises()
    await wrapper.get('select').setValue('prepared-cid')
    await wrapper.get('input').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect((wrapper.get('select').element as HTMLSelectElement).value).toBe(
      'prepared-cid',
    )
    expect(wrapper.text()).toContain('保留本次选择')
    expect(wrapper.text()).not.toContain('provider URL')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const calls = vi.mocked(client.rebindWorkspaceInstance!).mock.calls
    expect(calls[1]?.[1]).toEqual(calls[0]?.[1])
    expect(wrapper.text()).toContain('原记录不代表当前就绪')
  })
  it('shows fixed conflict reasons and empty preparation states', async () => {
    const client = api({
      rebindWorkspaceInstance: vi
        .fn()
        .mockRejectedValue(
          new ApiError(409, 'WORKSPACE_IN_USE', 'private text'),
        ),
    })
    const wrapper = render(client)
    await flushPromises()
    await wrapper.get('select').setValue('prepared-cid')
    await wrapper.get('input').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('待完成的释放事实')
    expect(wrapper.text()).not.toContain('private text')
    vi.mocked(client.getWorkspaceRebindOptions!).mockResolvedValue({
      ...options,
      availability: 'UNAVAILABLE',
      reason: 'REBIND_OLD_TARGET_NOT_DECLARED',
      items: [],
      total: 0,
    })
    await wrapper
      .findAll('button')
      .find((x) => x.text() === '重新读取目标')!
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('旧目标尚未在当前声明')
    expect(wrapper.find('select').exists()).toBe(false)
  })
  it('ignores stale options/history responses after a different instance is selected', async () => {
    let resolveOptions!: (value: WorkspaceRebindOptions) => void
    let resolveHistory!: (value: {
      items: WorkspaceBindingRecord[]
      offset: number
      limit: number
      total: number
    }) => void
    const client = api({
      getWorkspaceRebindOptions: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveOptions = resolve
            }),
        )
        .mockResolvedValue({
          ...options,
          current: { ...instance, id: 'other', proxmox_vm_id: 303 },
          items: [{ ...target, proxmox_vm_id: 404 }],
        }),
      getWorkspaceBindingHistory: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveHistory = resolve
            }),
        )
        .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 }),
    })
    const wrapper = render(client)
    await wrapper.setProps({
      instance: { ...instance, id: 'other', proxmox_vm_id: 303 },
    })
    await flushPromises()
    resolveOptions(options)
    resolveHistory({ items: [record], total: 1, offset: 0, limit: 20 })
    await flushPromises()
    expect(wrapper.text()).toContain('VM 303')
    expect(wrapper.text()).toContain('VM 404')
    expect(wrapper.text()).not.toContain('VM 202')
    await wrapper
      .findAll('button')
      .find((x) => x.text() === '绑定历史')!
      .trigger('click')
    expect(wrapper.text()).toContain('暂无受控绑定变更记录')
  })
  it('renders whitelisted history, traps keyboard focus and restores its trigger', async () => {
    const trigger = document.createElement('button')
    document.body.append(trigger)
    trigger.focus()
    const client = api({
      getWorkspaceBindingHistory: vi.fn().mockResolvedValue({
        items: [{ ...record, password: 'must-not-render' }],
        total: 1,
        offset: 0,
        limit: 20,
      }),
    })
    const wrapper = render(client, 'history')
    await flushPromises()
    expect(wrapper.text()).toContain('旧：old-node / VM 101 / old-cid')
    expect(wrapper.text()).toContain(
      '新：prepared-node / VM 202 / prepared-cid',
    )
    expect(wrapper.text()).not.toContain('must-not-render')
    const dialog = wrapper.get('[role="dialog"]')
    expect(document.activeElement).toBe(dialog.element)
    await dialog.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(dialog.element.contains(document.activeElement)).toBe(true)
    await dialog.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('close')).toHaveLength(1)
    wrapper.unmount()
    mounted.splice(mounted.indexOf(wrapper), 1)
    expect(document.activeElement).toBe(trigger)
  })
})
