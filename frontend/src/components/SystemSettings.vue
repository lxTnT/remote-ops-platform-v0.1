<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { CurrentUser, PlatformApi } from '@/api/platform'
import type { IntegrationSettings } from '@/api/settings'
import { formatApiDateTime } from '@/dateTime'
import { navigate, routePath } from '@/router'
import HttpsSettings from './HttpsSettings.vue'
import StatePanel from './StatePanel.vue'
import WorkspaceDurationSettings from './WorkspaceDurationSettings.vue'
import VmPowerPolicySettings from './VmPowerPolicySettings.vue'
import VmCapacityPolicySettings from './VmCapacityPolicySettings.vue'

const props = defineProps<{ api: PlatformApi; user: CurrentUser; showHttps?: boolean }>()
const general = { name: 'admin-settings' } as const
const https = { name: 'admin-settings', showHttps: true } as const
const allowed = computed(
  () =>
    props.user.role === 'ADMIN' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required,
)
const integrations = ref<IntegrationSettings | null>(null)
const error = ref('')
const revision = ref(0)
const idleMinutes = ref<number>()
const testing = ref(false)
const directoryResult = ref('')
const directoryMessages = {
  OK: '连接成功，已读取目录服务信息。',
  NOT_CONFIGURED: '域登录配置不完整，请核对接入参数。',
  DIRECTORY_IDENTITY_FAILED: '域控缺少身份核对能力，请检查目录服务配置。',
  DIRECTORY_PROFILE_FAILED: '无法读取目录根信息，请核对域控配置。',
  UNAVAILABLE: '无法连接目录，请核对域控网络、端口和证书。',
}
async function testDirectory() {
  if (!allowed.value || !props.api.testDirectoryConnection || testing.value) return
  testing.value = true
  directoryResult.value = ''
  try {
    const result = await props.api.testDirectoryConnection()
    directoryResult.value = directoryMessages[result.status] ?? directoryMessages.UNAVAILABLE
  } catch {
    directoryResult.value = '连接检测失败，请刷新页面后重试。'
  } finally {
    testing.value = false
  }
}
watch(
  [() => props.api, () => props.user.id, allowed, revision, () => props.showHttps],
  async ([api, , authorized, , onHttps], _, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    integrations.value = null
    error.value = ''
    if (!authorized || onHttps) return
    try {
      if (!api.getIntegrationSettings) throw new Error()
      const data = await api.getIntegrationSettings(request.signal)
      if (!request.signal.aborted) integrations.value = data
    } catch {
      if (!request.signal.aborted) error.value = '接入摘要暂不可用。'
    }
  },
  { immediate: true, flush: 'sync' },
)
function observed(value: string | null) {
  return value ? formatApiDateTime(value) : '暂无核验记录'
}
</script>

<template>
  <StatePanel
    v-if="!allowed"
    variant="forbidden"
    title="无权查看系统设置"
    message="此页面仅向已启用的管理员账号开放。请联系平台管理员开通所需权限。"
  />
  <section v-else class="content-section settings-page" aria-labelledby="settings-title">
    <div class="section-heading"><h1 id="settings-title">系统设置</h1></div>
    <nav v-if="api.getHttpsSettings" class="tabs-bar settings-sections" aria-label="设置分类">
      <a class="secondary-button" :href="routePath(general)" :aria-current="!showHttps ? 'page' : undefined" @click.left.exact.prevent="navigate(general)">常规设置</a>
      <a class="secondary-button" :href="routePath(https)" :aria-current="showHttps ? 'page' : undefined" @click.left.exact.prevent="navigate(https)">访问与证书</a>
    </nav>
    <HttpsSettings v-if="showHttps" :key="user.id" :api="api" />
    <template v-else>
      <WorkspaceDurationSettings :key="user.id" :api="api" :user-id="user.id" />
      <VmPowerPolicySettings v-if="api.getVmPowerPolicy" :key="'power-' + user.id" :api="api" @loaded="idleMinutes = $event" />
      <VmCapacityPolicySettings v-if="api.getVmCapacity" :key="'capacity-' + user.id" :api="api" :idle-minutes="idleMinutes" />
      <section class="panel" aria-labelledby="integrations-heading">
        <div class="panel-heading">
          <h2 id="integrations-heading">接入摘要</h2>
          <button class="secondary-button" type="button" @click="revision++">
            刷新摘要
          </button>
        </div>
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <p v-else-if="!integrations" class="muted" role="status">正在读取配置…</p>
        <dl v-else class="integration-details">
          <div>
            <dt>域账号登录</dt>
            <dd>
              {{ integrations.ldap.enabled ? '已启用' : '已关闭' }} ·
              {{
                integrations.ldap.configured ? '接入参数已配置' : '接入参数未就绪'
              }}
              <template v-if="integrations.ldap.transport">
                ·
                {{
                  integrations.ldap.transport === 'plain'
                    ? '内网 LDAP'
                    : 'StartTLS'
                }}
              </template>
              · 自助开通{{
                integrations.ldap.self_service_enabled ? '已启用' : '已关闭'
              }}
              <small>最近成功身份核验：{{
                observed(integrations.ldap.last_verified_at)
              }}</small>
              <button
                v-if="integrations.ldap.enabled && api.testDirectoryConnection"
                type="button"
                class="secondary-button compact-button"
                :disabled="testing"
                @click="testDirectory"
              >
                {{ testing ? '检测中…' : '测试 LDAP 连接' }}
              </button>
              <small v-if="directoryResult" role="status">{{ directoryResult }}</small>
            </dd>
          </div>
          <div>
            <dt>PVE 运行状态采样</dt>
            <dd>
              {{
                integrations.pve.configured ? '接入参数已配置' : '接入参数未就绪'
              }}
              · 后台控制{{
                integrations.pve.control_enabled === null
                  ? '待确认'
                  : integrations.pve.control_enabled
                    ? '已启用'
                    : '已关闭'
              }}
              <small>最近成功观测：{{
                observed(integrations.pve.last_success_at)
              }}</small>
            </dd>
          </div>
          <div>
            <dt>飞书医院目录</dt>
            <dd>
              最近成功同步：{{ observed(integrations.feishu.last_success_at) }}
            </dd>
          </div>
          <div>
            <dt>浏览器入口</dt>
            <dd>
              {{ integrations.browser.transport.toUpperCase() }}
              <small>证书最近核验：{{
                observed(integrations.browser.certificate_observed_at)
              }}</small>
              <small v-if="integrations.browser.certificate_expires_at">该次核验证书到期：{{
                observed(integrations.browser.certificate_expires_at)
              }}</small>
              <a v-if="api.getHttpsSettings" :href="routePath(https)" @click.left.exact.prevent="navigate(https)">查看当前证书</a>
            </dd>
          </div>
        </dl>
      </section>
      <section class="panel" aria-label="配置入口">
        <h2>配置入口</h2>
        <div class="settings-links">
          <button
            class="secondary-button"
            type="button"
            @click="navigate({ name: 'sync' })"
          >
            飞书同步设置与状态
          </button>
          <button
            class="secondary-button"
            type="button"
            @click="navigate({ name: 'admin-ops-health' })"
          >
            系统健康总览
          </button>
          <button
            class="secondary-button"
            type="button"
            @click="navigate({ name: 'admin-access' })"
          >
            医院授权
          </button>
          <button
            class="secondary-button"
            type="button"
            @click="navigate({ name: 'admin-resources' })"
          >
            Windows 资产与医院环境
          </button>
          <button
            class="secondary-button"
            type="button"
            @click="
              navigate({ name: 'admin-dashboard', showTransferSettings: true })
            "
          >
            文件中转紧急开关
          </button>
        </div>
      </section>
    </template>
  </section>
</template>
<style scoped>
.settings-sections { margin-bottom: 1rem; }
.settings-page > .panel + .panel { margin-top: 1rem; }
.integration-details {
  margin: 0;
}
.integration-details > div {
  display: grid;
  grid-template-columns: minmax(7rem, 0.33fr) 1fr;
  gap: 12px;
  padding: 12px 0;
  border-bottom: 1px solid var(--fe-border);
}
.integration-details dt {
  font-weight: 600;
}
.integration-details dd {
  margin: 0;
}
.integration-details small {
  display: block;
  color: var(--fe-muted);
}
.settings-links {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
