import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, platformApi, type PlatformApi } from '@/api/platform'
import type { HttpsEntry, HttpsView, SettingsApi } from '@/api/settings'
import { certificateStatus } from '@/httpsCertificate'
import { parseRoute, routePath } from '@/router'
import HttpsSettings from './HttpsSettings.vue'
import SystemSettings from './SystemSettings.vue'

const now = Date.now()
const day = 86_400_000
const entry: HttpsEntry = {
  host: '192.0.2.18',
  version: '1'.repeat(32),
  subject: 'TLS demo',
  issuer: 'Fixture CA',
  fingerprint: 'a'.repeat(64),
  observed_at: new Date(now).toISOString(),
  expires_at: new Date(now + 60 * day).toISOString(),
  domains: ['192.0.2.18'],
  dns: 'IP',
  checks: [],
  created_at: null,
}
const old = { ...entry, version: '3'.repeat(32) }
const domain = {
  ...entry,
  version: '2'.repeat(32),
  host: 'desk.example.org',
  dns: 'MATCH' as const,
}
const initial: HttpsView = {
  revision: '1'.repeat(64),
  current: entry,
  authority: {
    subject: 'RemoteOps Internal CA',
    issuer: 'RemoteOps Internal CA',
    observed_at: new Date(now).toISOString(),
    expires_at: new Date(now + 3650 * day).toISOString(),
    fingerprint: 'b'.repeat(64),
    checks: [],
  },
  draft: null,
  history: [old],
  presets: ['sample-1'],
  can_apply: false,
  block_reason: 'NO_DRAFT',
  operation: null,
}
const ready = { ...initial, draft: domain, can_apply: true, block_reason: null }
const downloadLabel = '下载 Windows 证书安装包'
async function setup(data: HttpsView = initial) {
  const read = vi.fn().mockResolvedValue(data)
  const write = vi.fn().mockResolvedValue(data)
  const download = vi.fn().mockResolvedValue(new Blob(['fixture'], { type: 'application/zip' }))
  const api: SettingsApi = {
    getHttpsSettings: read,
    changeHttpsSettings: write,
    downloadWindowsCaPackage: download,
  }
  const wrapper = mount(HttpsSettings, { props: { api } })
  await flushPromises()
  return { wrapper, read, write, download }
}
function button(wrapper: VueWrapper, text: string) {
  return wrapper.findAll('button').find((b) => b.text() === text)!
}
function attach(
  wrapper: VueWrapper,
  index: number,
  name: string,
  content: string,
) {
  const input = wrapper.findAll('input[type=file]')[index]
    .element as HTMLInputElement
  Object.defineProperty(input, 'files', {
    value: [{ name, size: content.length, text: async () => content }],
  })
}
afterEach(() => vi.unstubAllGlobals())
describe('HTTPS 入口管理', () => {
  it('isolates the admin tab and preserves the route across reloads', async () => {
    const read = vi.fn().mockResolvedValue(initial)
    const user = {
      id: 'test',
      role: 'OPERATOR' as const,
      name: 'demo',
      status: 'ACTIVE' as const,
    }
    const wrapper = mount(SystemSettings, {
      props: {
        api: { getHttpsSettings: read } as unknown as PlatformApi,
        user,
        showHttps: true,
      },
    })
    expect(read).not.toHaveBeenCalled()
    await wrapper.setProps({ user: { ...user, role: 'ADMIN' } })
    await flushPromises()
    expect(read).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('https://192.0.2.18')
    const route = { name: 'admin-settings' as const, showHttps: true }
    expect(parseRoute(routePath(route))).toEqual(route)
    await wrapper.setProps({
      user: { ...user, role: 'ADMIN', password_change_required: true },
    })
    expect(wrapper.text()).not.toContain(entry.host)
    wrapper.unmount()
  })
  it.each([
    [91, '有效'],
    [90, '请安排更新'],
    [31, '请安排更新'],
    [30, '即将到期'],
    [14, '即将到期'],
    [7, '紧急'],
    [0, '已过期'],
    [-1, '已过期'],
  ] as const)('checks %s days expiry threshold', (days, expected) => {
    const actual = certificateStatus(
      { ...entry, expires_at: new Date(now + day * days).toISOString() },
      now,
    )
    expect(actual.label).toContain(expected)
  })
  it('distinguishes unavailable data from a valid certificate', () => {
    expect(certificateStatus({ ...entry, observed_at: null }).label).toBe(
      '状态待核实',
    )
    expect(certificateStatus({ ...entry, checks: ['DRIFT'] }).tone).toBe(
      'danger',
    )
  })
  it('shows the trusted root CA and only enables download for public material', async () => {
    const { wrapper } = await setup()
    expect(wrapper.get('.authority').text()).toContain(
      'RemoteOps Internal CA',
    )
    expect(wrapper.get('.authority').text()).toContain('B'.repeat(64))
    expect(wrapper.get('.authority').findAll('button')).toHaveLength(1)
    expect(wrapper.get('.authority a').attributes('href')).toBe('/help?chapter=browser-trust')
    expect(button(wrapper, downloadLabel).attributes('disabled')).toBeUndefined()

    const unavailable = {
      ...initial,
      authority: {
        ...initial.authority,
        subject: null,
        issuer: null,
        observed_at: null,
        expires_at: null,
        fingerprint: null,
        checks: ['UNAVAILABLE'],
      },
    }
    const unavailableWrapper = await setup(unavailable)
    expect(unavailableWrapper.wrapper.get('.authority').text()).toContain(
      '根证书待核实',
    )
    expect(
      button(unavailableWrapper.wrapper, downloadLabel).attributes('disabled'),
    ).toBeDefined()
    unavailableWrapper.wrapper.unmount()
    wrapper.unmount()
  })
  it('rechecks the root CA before an actual download click', async () => {
    const createObjectURL = vi.fn(() => 'blob:fixture')
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = createObjectURL
      static revokeObjectURL = vi.fn()
    })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const clock = vi.spyOn(Date, 'now').mockReturnValue(now)
    const { wrapper, download } = await setup({
      ...initial, current: { ...entry, expires_at: new Date(now + 3700 * day).toISOString() },
    })
    try {
      await button(wrapper, downloadLabel).trigger('click')
      await flushPromises()
      expect(download).toHaveBeenCalledWith(initial.revision, initial.authority.fingerprint, expect.any(AbortSignal))
      expect(click).toHaveBeenCalledOnce()
      expect(click.mock.instances[0]).toHaveProperty('download', 'RemoteOps-CA-Windows.zip')
      expect(createObjectURL).toHaveBeenCalledOnce()

      clock.mockReturnValue(now + 3649 * day)
      await button(wrapper, downloadLabel).trigger('click')
      await flushPromises()
      expect(click).toHaveBeenCalledTimes(2)
      expect(createObjectURL).toHaveBeenCalledTimes(2)

      for (const days of [3650, 3651]) {
        clock.mockReturnValue(now + days * day)
        await button(wrapper, downloadLabel).trigger('click')
        expect(click).toHaveBeenCalledTimes(2)
        expect(createObjectURL).toHaveBeenCalledTimes(2)
        expect(wrapper.text()).toContain('证书状态已变化，请重新载入后再下载。')
      }
    } finally {
      wrapper.unmount()
      clock.mockRestore()
      click.mockRestore()
    }
  })
  it('requires a new view after a certificate rotation and never replays the download', async () => {
    const { wrapper, download } = await setup()
    download.mockRejectedValueOnce(new ApiError(409, 'HTTPS_CONFLICT', 'SECRET'))
    await button(wrapper, downloadLabel).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('重新载入并核对指纹')
    expect(wrapper.text()).not.toContain('SECRET')
    expect(button(wrapper, downloadLabel).attributes('disabled')).toBeDefined()
    await button(wrapper, '重新载入').trigger('click')
    await flushPromises()
    expect(download).toHaveBeenCalledOnce()
    expect(button(wrapper, downloadLabel).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
  it('requests the selected certificate package without caching, redirects or HTML fallback', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response('zip', { headers: { 'Content-Type': 'application/zip' } }))
      .mockResolvedValueOnce(new Response('login', { headers: { 'Content-Type': 'text/html' } }))
    vi.stubGlobal('fetch', fetch)
    const download = () => platformApi.downloadWindowsCaPackage!(initial.revision, 'b'.repeat(64))
    expect((await download()).type).toBe('application/zip')
    expect(fetch).toHaveBeenCalledWith('/api/v1/admin/settings/https/windows-package',
      expect.objectContaining({
        cache: 'no-store', redirect: 'error', credentials: 'include',
        headers: { Accept: 'application/zip', 'If-Match': `"${initial.revision}.${'b'.repeat(64)}"` },
      }))
    await expect(download()).rejects.toMatchObject({ code: 'HTTPS_UNAVAILABLE' })
  })
  it('keeps original IP as current while pending DNS blocks activation', async () => {
    const { wrapper, write } = await setup()
    write.mockResolvedValueOnce({
      ...initial,
      draft: { ...domain, dns: 'UNKNOWN', checks: ['DNS_PENDING'] },
      block_reason: 'DOMAIN_PENDING',
    })
    await button(wrapper, '创建草稿').trigger('click')
    const input = wrapper.get('.editor input[type=text]')
    expect((input.element as HTMLInputElement).value).toBe(entry.host)
    await input.setValue('https://desk.example.org:444')
    await wrapper.get('.editor').trigger('submit')
    expect(write).not.toHaveBeenCalled()
    await input.setValue(domain.host)
    await wrapper.get('select').setValue('PRESET')
    await wrapper.findAll('select')[1].setValue('sample-1')
    await wrapper.get('.editor').trigger('submit')
    await flushPromises()
    expect(write.mock.calls[0][0]).toEqual({
      action: 'draft',
      revision: initial.revision,
      host: domain.host,
      key_mode: 'PRESET',
      preset: 'sample-1',
    })
    expect(wrapper.get('.current').text()).toContain(entry.host)
    expect(wrapper.text()).toContain('DNS 暂未解析')
    expect(button(wrapper, '应用配置').attributes('disabled')).toBeDefined()
    await button(wrapper, '重新检测入口与草稿').trigger('click')
    expect(write.mock.calls[1][0]).toEqual({
      action: 'check',
      revision: initial.revision,
    })
    wrapper.unmount()
  })
  it('does not leak input or submit again after a stale draft', async () => {
    vi.stubGlobal('isSecureContext', true)
    const { wrapper, read, write } = await setup()
    const secret =
      '-----BEGIN PRIVATE KEY-----\nfixture-redacted\n-----END PRIVATE KEY-----'
    const cert =
      '-----BEGIN CERTIFICATE-----\nfixture-public\n-----END CERTIFICATE-----'
    write.mockRejectedValueOnce(new ApiError(409, 'HTTPS_CONFLICT', secret))
    await button(wrapper, '创建草稿').trigger('click')
    await wrapper.get('select').setValue('UPLOAD')
    attach(wrapper, 0, 'test.crt', cert)
    attach(wrapper, 1, 'test.key', secret)
    await wrapper.get('.editor').trigger('submit')
    await flushPromises()
    expect(write.mock.calls[0][0]).toEqual({
      action: 'draft',
      host: entry.host,
      key_mode: 'UPLOAD',
      certificate_pem: cert,
      private_key_pem: secret,
      revision: initial.revision,
    })
    expect(wrapper.html()).not.toContain('fixture-redacted')
    expect(wrapper.html()).not.toContain('fixture-public')
    expect(wrapper.find('input[type=file]').exists()).toBe(false)
    expect(wrapper.text()).toContain('配置已被其他操作更新')
    expect(button(wrapper, '创建草稿').attributes('disabled')).toBeDefined()
    await button(wrapper, '重新载入').trigger('click')
    await flushPromises()
    expect(read).toHaveBeenCalledTimes(2)
    expect(write).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
  it('blocks a private key upload from an insecure context', async () => {
    vi.stubGlobal('isSecureContext', false)
    const { wrapper, write } = await setup()
    await button(wrapper, '创建草稿').trigger('click')
    await wrapper.get('select').setValue('UPLOAD')
    attach(wrapper, 1, 'sample.key', 'fixture')
    await wrapper.get('.editor').trigger('submit')
    expect(write).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('通过受信任的 HTTPS 入口访问')
    wrapper.unmount()
  })
  it('rejects mixed private material in the certificate field before upload', async () => {
    const { wrapper, write } = await setup()
    await button(wrapper, '创建草稿').trigger('click')
    attach(
      wrapper,
      0,
      'combined.pem',
      '-----BEGIN CERTIFICATE-----\n-----BEGIN PRIVATE KEY-----',
    )
    await wrapper.get('.editor').trigger('submit')
    await flushPromises()
    expect(write).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('请分别选择')
    wrapper.unmount()
  })
  it('restores history into a draft and discards only after confirmation', async () => {
    const { wrapper, write } = await setup()
    write.mockResolvedValueOnce({
      ...initial,
      draft: old,
      block_reason: 'VALIDATION_REQUIRED',
    })
    await button(wrapper, '恢复为草稿').trigger('click')
    expect(write).not.toHaveBeenCalled()
    await wrapper.get('.confirmation').trigger('submit')
    await flushPromises()
    expect(write.mock.calls[0][0]).toEqual({
      action: 'restore',
      version: old.version,
      revision: initial.revision,
    })
    await button(wrapper, '撤销草稿').trigger('click')
    expect(write).toHaveBeenCalledOnce()
    await wrapper.get('.confirmation').trigger('submit')
    await flushPromises()
    expect(write.mock.calls[1][0]).toEqual({
      action: 'discard',
      revision: initial.revision,
    })
    expect(wrapper.text()).toContain('尚未创建草稿')
    wrapper.unmount()
  })
  it('keeps publication pending until readback, without leaking a raw failure', async () => {
    const { wrapper, write, read } = await setup(ready)
    write.mockResolvedValueOnce({
      ...ready,
      block_reason: 'BUSY',
      operation: '7'.repeat(32),
      can_apply: false,
    })
    await button(wrapper, '应用配置').trigger('click')
    await wrapper.get('.confirmation input').setValue('other.example.org')
    await wrapper.get('.confirmation').trigger('submit')
    expect(write).not.toHaveBeenCalled()
    await wrapper.get('.confirmation input').setValue(domain.host)
    await wrapper.get('.confirmation').trigger('submit')
    await flushPromises()
    expect(write.mock.calls[0][0]).toEqual({
      action: 'apply',
      revision: ready.revision,
      confirm_host: domain.host,
    })
    expect(wrapper.text()).toContain('已受理')
    expect(wrapper.text()).not.toContain('入口已更新')
    expect(wrapper.get('.current').text()).toContain(entry.host)
    expect(button(wrapper, '应用配置').attributes('disabled')).toBeDefined()
    read.mockRejectedValueOnce(new Error('SECRET'))
    await button(wrapper, '重新载入').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('SECRET')
    expect(wrapper.text()).not.toContain(entry.host)
    wrapper.unmount()
  })
  it('sends sensitive changes only via non-redirecting JSON POST', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue({ ok: true, json: async () => initial })
    vi.stubGlobal('fetch', fetch)
    await platformApi.changeHttpsSettings!({
      action: 'draft',
      revision: initial.revision,
      key_mode: 'CURRENT',
      host: entry.host,
    })
    const [path, init] = fetch.mock.calls[0]
    expect(path).toBe('/api/v1/admin/settings/https/draft')
    expect(init).toMatchObject({
      method: 'POST',
      credentials: 'include',
      cache: 'no-store',
      redirect: 'error',
    })
    expect(JSON.parse(init.body)).toEqual({
      revision: initial.revision,
      key_mode: 'CURRENT',
      host: entry.host,
    })
  })
})
