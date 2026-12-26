import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
  platformApi,
} from '@/api/platform'

import ResourceOnboardingWizard from './ResourceOnboardingWizard.vue'

// Only transport is synthetic: the component calls the real PlatformApi serializer.
const vm = {
  node: 'synthetic-node',
  vm_id: 111,
  name: 'Synthetic Windows VM',
  status: 'RUNNING',
  selection_marker: 'a'.repeat(64),
}
const environment = {
  id: 'environment-redacted',
  hospital_id: 'hospital-redacted',
  name: 'Synthetic existing dedicated environment',
  status: 'DISABLED',
  workspace_policy: 'DEDICATED',
}
const detected = {
  mode: 'AUTO', state: 'READY', revision: 1, ipv4: '192.0.2.111',
  observed_at: '2026-10-01T01:02:00Z', failures: 0, reason: null, agent_enabled: true,
}

function transport(failFirstOptions = false) {
  let failuresRemaining = failFirstOptions ? 1 : 0
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost')
      let body: unknown
      let status = 200
      switch (url.pathname) {
        case '/api/v1/admin/workspace-network/discover':
          expect(url.searchParams.get('node')).toBe(vm.node)
          expect(url.searchParams.get('vm_id')).toBe(String(vm.vm_id))
          body = detected
          break
        case '/api/v1/admin/workspace-instances/instance-redacted':
          body = { id: 'instance-redacted', workspace_instance_id: 'instance-redacted',
            status: 'MAINTENANCE', proxmox_node: vm.node, proxmox_vm_id: vm.vm_id,
            network: { ...detected, mode: 'MANUAL', revision: 0, state: 'MANUAL', ipv4: null } }
          break
        case '/api/v1/admin/workspace-instances/instance-redacted/network':
          expect(init?.method).toBe('PUT')
          expect(JSON.parse(String(init?.body))).toEqual({ mode: 'AUTO', revision: 0 })
          body = detected
          break
        case '/api/v1/admin/resource-onboarding/capabilities':
          body = {
            available: true,
            modes: ['CREATE', 'CREDENTIAL_UPDATE'],
            certificate_policy: 'COMPANY_TEST_VM_EXCEPTION',
            certificate_exception_approval:
              COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_APPROVAL,
          }
          break
        case '/api/v1/admin/workspace-registration/pve-instances':
          expect(url.searchParams.get('limit')).toBe('100')
          body = {
            availability: 'AVAILABLE',
            items: [vm],
            total: 1,
            offset: 0,
            limit: 100,
          }
          break
        case '/api/v1/workspace-pools':
          expect(url.searchParams.get('limit')).toBe('100')
          body = []
          break
        case '/api/v1/admin/remote-environment-options/search': {
          expect(init?.method).toBe('POST')
          const limit = Number(JSON.parse(String(init?.body)).limit)
          // Mirrors the actual route bound; a return to limit100 must fail this flow.
          if (limit < 1 || limit > 50 || failuresRemaining-- > 0) {
            status = 422
            body = { detail: { code: 'VALIDATION_ERROR' } }
          } else {
            body = { items: [environment], total: 1, offset: 0, limit }
          }
          break
        }
        case '/api/v1/admin/resource-onboarding/operations':
          if (init?.method === 'POST') {
            const submitted = JSON.parse(String(init.body))
            status = 202
            body = {
              operation_key: submitted.operation_key,
              mode: submitted.mode,
              proxmox_node: submitted.proxmox_node,
              proxmox_vm_id: submitted.proxmox_vm_id,
              pve_selection_marker: submitted.pve_selection_marker,
              pool_id: submitted.pool_id,
              dedicated_environment_id: submitted.dedicated_environment_id,
              id: 'operation-redacted',
              status: 'COMPLETED',
              stage: 'COMPLETED',
              reason_code: 'NONE',
              credentials_received: true,
              result_instance_id: 'instance-redacted',
            }
          } else {
            expect(url.searchParams.get('limit')).toBe('100')
            body = { items: [], total: 0, offset: 0, limit: 100 }
          }
          break
        default:
          throw new Error('Unexpected synthetic HTTP endpoint: ' + url.pathname)
      }
      return { ok: status < 400, status, json: async () => body }
    },
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => vi.unstubAllGlobals())

describe('ResourceOnboardingWizard real API contract', () => {
  it.each([false, true])(
    'loads legal options for an existing hospital context then submits once (retry=%s)',
    async (retry) => {
      const fetchMock = transport(retry)
      const wrapper = mount(ResourceOnboardingWizard, {
        props: {
          api: platformApi,
          user: {
            id: 'admin-redacted',
            name: 'Synthetic ADMIN',
            role: 'ADMIN',
            status: 'ACTIVE',
          },
          instances: [],
        },
      })
      await flushPromises()
      await wrapper.vm.openCreateWithContext({
        dedicatedEnvironmentId: environment.id,
      })
      await flushPromises()
      if (retry) {
        expect(wrapper.text()).toContain('无法读取受控虚拟机或归属选项')
        await wrapper
          .get('[data-testid="reload-onboarding-options"]')
          .trigger('click')
        await flushPromises()
      }
      const optionCalls = fetchMock.mock.calls.filter(([url]) =>
        String(url).includes('/admin/remote-environment-options'),
      )
      expect(optionCalls).toHaveLength(retry ? 2 : 1)
      expect(optionCalls.every(([url]) => String(url) === '/api/v1/admin/remote-environment-options/search')).toBe(true)
      expect(optionCalls.every(([, init]) => {
        const body = JSON.parse(String(init?.body))
        return body.offset === 0 && body.limit === 50 && !('q' in body)
      })).toBe(true)
      expect(wrapper.get('[data-testid="onboarding-vm"]').text()).toContain(
        vm.name,
      )
      await wrapper
        .get('[data-testid="onboarding-vm"]')
        .setValue(vm.selection_marker)
      await wrapper
        .get('[data-testid="onboarding-assignment"]')
        .setValue('DEDICATED')
      expect(
        wrapper.get('[data-testid="onboarding-environment"]').text(),
      ).toContain(environment.name)
      await wrapper
        .get('[data-testid="onboarding-environment"]')
        .setValue(environment.id)
      await flushPromises()
      expect(wrapper.get<HTMLInputElement>('[data-testid="address-auto"]').element.checked).toBe(true)
      expect(wrapper.text()).toContain('预览 IPv4：192.0.2.111')
      if (retry) {
        await wrapper.get('[data-testid="address-manual"]').setValue()
        await wrapper.get('[data-testid="onboarding-hostname"]').setValue('192.0.2.111')
      }
      await wrapper.get('[data-testid="onboarding-port"]').setValue('3389')
      await wrapper
        .get('[data-testid="onboarding-username"]')
        .setValue('synthetic-admin')
      await wrapper
        .get('[data-testid="onboarding-password"]')
        .setValue('synthetic-only-password')
      await wrapper.get('form').trigger('submit')
      expect(wrapper.get('[data-testid="onboarding-review"]').text()).toContain(
        vm.name,
      )
      expect(wrapper.text()).not.toContain('synthetic-only-password')
      expect(
        fetchMock.mock.calls.filter(([url, init]) => init?.method === 'POST' && String(url) === '/api/v1/admin/resource-onboarding/operations'),
      ).toHaveLength(0)
      await wrapper.get('[data-testid="submit-onboarding"]').trigger('click')
      await flushPromises()
      const posts = fetchMock.mock.calls.filter(
        ([url, init]) => init?.method === 'POST' && String(url) === '/api/v1/admin/resource-onboarding/operations',
      )
      expect(posts).toHaveLength(1)
      expect(posts[0]?.[0]).toBe('/api/v1/admin/resource-onboarding/operations')
      expect(JSON.parse(String(posts[0]?.[1]?.body))).toEqual({
        operation_key: expect.any(String),
        vm_power_enabled: true,
        mode: 'CREATE',
        proxmox_node: vm.node,
        proxmox_vm_id: 111,
        pve_selection_marker: vm.selection_marker,
        pool_id: null,
        dedicated_environment_id: environment.id,
        credentials: {
          hostname: '192.0.2.111',
          port: 3389,
          username: 'synthetic-admin',
          password: 'synthetic-only-password',
          domain: null,
        },
      })
      expect(wrapper.text()).toContain('已登记为维护')
      const modes = fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')
      expect(modes).toHaveLength(retry ? 0 : 1)
      if (!retry) expect(wrapper.text()).toContain('已确认地址模式：自动获取')
      expect(wrapper.text()).not.toContain('synthetic-only-password')
      expect(wrapper.find('input[type="password"]').exists()).toBe(false)
      wrapper.unmount()
    },
  )
})
