<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type {
  HttpsChange,
  HttpsDraft,
  HttpsView,
  SettingsApi,
} from '@/api/settings'
import { ApiError } from '@/api/platform'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import { helpPath, navigate, routePath } from '@/router'
import {
  certificateStatus,
  httpsAddress,
  httpsMessage,
  validHttpsHost,
} from '@/httpsCertificate'
import HttpsEntryDetails from './HttpsEntryDetails.vue'

const props = defineProps<{ api: SettingsApi }>()
const audit = { name: 'admin-audit', auditView: 'operation' } as const
const view = ref<HttpsView | null>(null)
const editing = ref(false)
const host = ref('')
const keyMode = ref<HttpsDraft['key_mode']>('CURRENT')
const preset = ref('')
const certificate = ref<HTMLInputElement>()
const privateKey = ref<HTMLInputElement>()
const confirmHost = ref('')
const confirm = ref<'discard' | 'apply' | 'restore' | null>(null)
const restoreVersion = ref('')
const activeForm = ref<HTMLFormElement>()
const busy = ref(false)
const stale = ref(false)
const error = ref('')
const notice = ref('')
let request: AbortController | undefined
const draft = computed(() => view.value?.draft)
const domainChange = computed(
  () => draft.value?.host !== view.value?.current.host,
)
const blocked = computed(
  () =>
    busy.value ||
    stale.value ||
    !props.api.changeHttpsSettings ||
    view.value?.block_reason === 'BUSY' ||
    view.value?.block_reason === 'RECOVERY_REQUIRED',
)
const canApply = computed(
  () =>
    !blocked.value &&
    !editing.value &&
    view.value?.can_apply === true &&
    view.value.block_reason === null &&
    !!draft.value &&
    !!draft.value.fingerprint &&
    draft.value.checks.length === 0 &&
    ['MATCH', 'IP'].includes(draft.value.dns) &&
    validHttpsHost(draft.value.host),
)
const restoreEntry = computed(() =>
  view.value?.history.find((entry) => entry.version === restoreVersion.value),
)
const authority = computed(() => view.value?.authority)
const authorityStatus = computed(() => certificateStatus(authority.value ?? null))
const canDownload = computed(() => {
  const current = view.value?.current
  const root = authority.value
  return !!props.api.downloadWindowsCaPackage && !busy.value && !stale.value &&
    !editing.value && !confirm.value && !view.value?.operation && current?.dns === 'IP' &&
    [current, root].every((entry) => entry?.observed_at && entry.expires_at &&
      entry.fingerprint && !entry.checks.length)
})

function closeEditor() {
  editing.value = false
  error.value = ''
  host.value = ''
  keyMode.value = 'CURRENT'
  preset.value = ''
  if (certificate.value) certificate.value.value = ''
  if (privateKey.value) privateKey.value.value = ''
}
function resetConfirmation() {
  confirm.value = null
  confirmHost.value = ''
  restoreVersion.value = ''
}
function showForm() {
  void nextTick(() => {
    activeForm.value?.scrollIntoView?.({ block: 'center' })
    activeForm.value?.querySelector('input')?.focus({ preventScroll: true })
  })
}
function edit() {
  if (blocked.value || !view.value) return
  resetConfirmation()
  notice.value = error.value = ''
  host.value = draft.value?.host || view.value.current.host
  editing.value = true
  showForm()
}
function startConfirmation(
  action: 'apply' | 'discard' | 'restore',
  version = '',
) {
  if (blocked.value || editing.value || (action === 'apply' && !canApply.value))
    return
  resetConfirmation()
  notice.value = error.value = ''
  restoreVersion.value = version
  confirm.value = action
  showForm()
}
function failure(cause: unknown, write: boolean) {
  if (cause instanceof ApiError) {
    if (cause.status === 403) return '当前账号无权管理访问与证书。'
    if (write && cause.code === 'HTTPS_UNAVAILABLE')
      return '入口管理服务未返回确认。请重新载入查看实际状态，不要重复提交。'
    if (typeof cause.code === 'string' && cause.code.startsWith('HTTPS_'))
      return httpsMessage(cause.code)
  }
  return write
    ? '操作结果暂时无法确认。请重新载入查看实际状态，不要重复提交。'
    : '无法读取访问与证书配置，请稍后重新载入。'
}
function begin() {
  request?.abort()
  request = new AbortController()
  busy.value = true
  notice.value = error.value = ''
  resetConfirmation()
  return request.signal
}
async function load() {
  const signal = begin()
  closeEditor()
  view.value = null
  try {
    const result = await props.api.getHttpsSettings?.(signal)
    if (!result?.current) throw new Error()
    if (!signal.aborted) {
      view.value = result
      stale.value = false
    }
  } catch (cause) {
    if (!signal.aborted) error.value = failure(cause, false)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
watch(() => props.api, load, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => request?.abort())

async function change(payload: HttpsChange, signal = begin()) {
  try {
    const result = await props.api.changeHttpsSettings?.(payload, signal)
    if (signal.aborted) return
    if (!result?.current || !result.revision) throw new Error()
    view.value = result
    switch (payload.action) {
      case 'apply':
        notice.value =
          result.operation && result.block_reason === 'BUSY'
            ? `已受理，正在后台应用。请稍后重新载入，确认前不要重复提交。${payload.confirm_host !== result.current.host ? `切换成功后请从 ${httpsAddress(payload.confirm_host)} 重新登录。` : ''}`
            : '请重新载入核对当前入口及变更状态，确认前不要再次提交。'
        stale.value = true
        break
      case 'check':
        notice.value = '检测完成，请核对下方结果。'
        break
      case 'discard':
        notice.value = '草稿已撤销，当前入口未改变。'
        break
      case 'restore':
        notice.value = '已从历史版本生成草稿。核对并确认应用后才会生效。'
        break
      case 'draft':
        notice.value = '草稿已保存，当前入口未改变。'
        break
    }
  } catch (cause) {
    if (!signal.aborted) {
      stale.value = true
      error.value = failure(cause, true)
    }
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

async function saveDraft() {
  if (blocked.value || !view.value || !editing.value) return
  const name = host.value.trim().toLowerCase()
  const cert = certificate.value?.files?.[0]
  const key =
    keyMode.value === 'UPLOAD' ? privateKey.value?.files?.[0] : undefined
  if (!validHttpsHost(name)) {
    error.value = '请输入 IP 或完整域名，不含 https://、端口和路径。'
    return
  }
  if (
    (cert &&
      (!/\.(pem|cer|crt)$/i.test(cert.name) ||
        !cert.size ||
        cert.size > 128 * 1024)) ||
    (keyMode.value === 'UPLOAD' &&
      (!key ||
        !/\.(key|pem)$/i.test(key.name) ||
        !key.size ||
        key.size > 32 * 1024)) ||
    (keyMode.value === 'PRESET' && !view.value.presets.includes(preset.value))
  ) {
    error.value = '请选择有效的 PEM 文件或服务器预置私钥。'
    return
  }
  const mode = keyMode.value
  if (mode === 'UPLOAD' && !window.isSecureContext) {
    error.value = '当前浏览器未确认安全连接。请先通过受信任的 HTTPS 入口访问。'
    return
  }
  const alias = preset.value
  const revision = view.value.revision
  const signal = begin()
  closeEditor()
  try {
    // Keep PEM contents in this single request only: never reactive state, URL or storage.
    const [chain, secret] = await Promise.all([cert?.text(), key?.text()])
    if (signal.aborted) return
    if (
      (cert &&
        (!chain?.includes('-----BEGIN CERTIFICATE-----') ||
          chain.includes('PRIVATE KEY'))) ||
      (key &&
        (!secret ||
          !/-----BEGIN (?:RSA |EC )?PRIVATE KEY-----/.test(secret) ||
          secret.includes('ENCRYPTED')))
    ) {
      error.value =
        '请分别选择 PEM 证书链与未加密的 PEM 私钥。文件已清空，请重新选择。'
      return
    }
    const shared = {
      host: name,
      revision,
      ...(chain ? { certificate_pem: chain } : {}),
    }
    const binding =
      mode === 'UPLOAD'
        ? { key_mode: mode, private_key_pem: secret! }
        : mode === 'PRESET'
          ? { key_mode: mode, preset: alias }
          : { key_mode: mode }
    await change({ action: 'draft', ...shared, ...binding }, signal)
  } catch {
    if (!signal.aborted) error.value = '文件无法读取，请重新选择。'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
function commitConfirmation() {
  if (!view.value || blocked.value || editing.value) return
  const revision = view.value.revision
  if (
    confirm.value === 'apply' &&
    canApply.value &&
    draft.value &&
    confirmHost.value === draft.value.host
  )
    void change({ action: 'apply', revision, confirm_host: confirmHost.value })
  else if (confirm.value === 'discard' && draft.value)
    void change({ action: 'discard', revision })
  else if (confirm.value === 'restore' && restoreEntry.value)
    void change({
      action: 'restore',
      revision,
      version: restoreEntry.value.version,
    })
}

async function downloadAuthority() {
  const root = authority.value
  const settings = view.value
  if (!canDownload.value || !root?.fingerprint || !settings || !props.api.downloadWindowsCaPackage)
    return
  if ([root, settings.current].some(({ expires_at }) => {
    const expires = expires_at && parseApiDateTime(expires_at)
    return !expires || expires.getTime() <= Date.now()
  })) {
    stale.value = true
    error.value = '证书状态已变化，请重新载入后再下载。'
    return
  }
  const signal = begin()
  try {
    const blob = await props.api.downloadWindowsCaPackage(settings.revision, root.fingerprint, signal)
    if (signal.aborted) return
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = 'RemoteOps-CA-Windows.zip'
      link.click()
    } finally {
      URL.revokeObjectURL(url)
    }
  } catch (cause) {
    if (!signal.aborted) {
      stale.value = true
      error.value = cause instanceof ApiError && cause.status === 409
        ? '入口或根证书已更换，请重新载入并核对指纹。'
        : '无法获取安装包，请重新载入并检查当前入口和根证书状态。'
    }
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
</script>

<template>
  <section
    class="https-settings"
    aria-labelledby="https-title"
    :aria-busy="busy"
  >
    <header class="actions">
      <h2 id="https-title">访问与证书</h2>
      <a class="ghost-button compact-button" :href="routePath(audit)" @click.left.exact.prevent="navigate(audit)">操作日志</a>
      <button
        type="button"
        class="secondary-button compact-button"
        :disabled="busy || editing"
        @click="load"
      >
        重新载入
      </button>
    </header>
    <p v-if="busy" class="muted" role="status">正在核对入口配置，请稍候…</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="error && !editing" class="form-error" role="alert">
      {{ error
      }}<template v-if="stale"> 以下为上次读取的状态，请重新载入。</template>
    </p>
    <template v-if="view">
      <p v-if="view.operation" class="muted">操作编号：{{ view.operation }}</p>
      <p
        v-if="view.block_reason === 'RECOVERY_REQUIRED'"
        class="notice error-notice"
        role="alert"
      >
        {{ httpsMessage(view.block_reason) }}
      </p>
      <p
        v-if="view.block_reason === 'BUSY' && !notice"
        class="notice"
        role="status"
      >
        当前有活动或变更任务，请稍后重新载入，确认处理结果。
      </p>
      <div class="comparison">
        <section class="panel current" aria-label="当前生效配置">
          <h3>当前生效配置</h3>
          <HttpsEntryDetails :entry="view.current" />
          <div class="actions">
            <button
              type="button"
              class="secondary-button"
              :disabled="blocked || editing || !!confirm"
              @click="change({ action: 'check', revision: view.revision })"
            >
              {{ draft ? '重新检测入口与草稿' : '检测访问状态' }}
            </button>
          </div>
        </section>
        <section class="panel authority" aria-label="受信任根证书">
          <h3>受信任根证书</h3>
          <template v-if="authority">
            <div class="address">
              <strong>{{ authority.subject || '根证书待核实' }}</strong>
              <span
                class="status-pill"
                :class="`tone-${authorityStatus.tone}`"
              >
                {{ authorityStatus.label }}
              </span>
            </div>
            <dl>
              <div>
                <dt>签发机构</dt>
                <dd>{{ authority.issuer || '待核实' }}</dd>
              </div>
              <div>
                <dt>到期时间</dt>
                <dd>
                  {{
                    authority.expires_at
                      ? formatApiDateTime(authority.expires_at)
                      : '待核实'
                  }}
                </dd>
              </div>
              <div>
                <dt>最近核验</dt>
                <dd>
                  {{
                    authority.observed_at
                      ? formatApiDateTime(authority.observed_at)
                      : '暂无核验记录'
                  }}
                </dd>
              </div>
            </dl>
            <details>
              <summary>根证书详情</summary>
              <dl>
                <div>
                  <dt>SHA-256 指纹</dt>
                  <dd>{{ authority.fingerprint?.toUpperCase() || '待核实' }}</dd>
                </div>
              </dl>
            </details>
            <ul v-if="authority.checks.length" class="form-error">
              <li v-for="code in authority.checks" :key="code">
                {{ code === 'INVALID_USAGE' ? '此文件不是可用的根证书。' : httpsMessage(code) }}
              </li>
            </ul>
            <div class="actions">
              <button
                type="button"
                class="secondary-button"
                :disabled="!canDownload"
                @click="downloadAuthority"
              >
                下载 Windows 证书安装包
              </button>
              <a :href="helpPath('browser-trust')" @click.left.exact.prevent="navigate({ name: 'help', chapterId: 'browser-trust' })">安装说明</a>
            </div>
            <p v-if="view.current.dns !== 'IP'" class="muted">安装包仅适用于固定 IP 入口。</p>
            <p class="muted">
              将 ZIP 发给员工，另行提供 SHA-256 指纹。请先全部解压，再双击「安装证书.cmd」。
              同一根 CA 签发的服务器证书更新后无需重复安装。
            </p>
          </template>
          <p v-else class="muted">根证书状态待核实。</p>
        </section>
        <section class="panel" aria-label="待生效配置">
          <h3>待生效配置</h3>
          <template v-if="draft">
            <HttpsEntryDetails :entry="draft" draft />
            <p class="muted">
              {{
                domainChange
                  ? '将更换访问地址，切换后需要重新登录。'
                  : '访问地址不变，仅更新证书配置。'
              }}
            </p>
            <p
              v-if="
                view.block_reason &&
                  !['RECOVERY_REQUIRED', 'BUSY'].includes(view.block_reason)
              "
              class="notice"
            >
              {{ httpsMessage(view.block_reason) }}
            </p>
            <p v-else-if="!view.can_apply && !view.block_reason" class="notice">
              当前不允许应用配置，请重新检测。
            </p>
          </template>
          <div v-else class="empty-draft">
            <strong>尚未创建草稿</strong>
            <p class="muted">
              续期时可保留当前地址。新域名尚未解析时，也可先保存草稿，不影响当前入口。
            </p>
          </div>
          <div v-if="!editing && !confirm" class="actions">
            <button
              v-if="draft"
              type="button"
              class="primary-button"
              :disabled="!canApply"
              @click="startConfirmation('apply')"
            >
              应用配置
            </button>
            <button
              type="button"
              :class="draft ? 'secondary-button' : 'primary-button'"
              :disabled="blocked"
              @click="edit"
            >
              {{ draft ? '替换草稿' : '创建草稿' }}
            </button>
            <button
              v-if="draft"
              type="button"
              class="ghost-button"
              :disabled="blocked"
              @click="startConfirmation('discard')"
            >
              撤销草稿
            </button>
          </div>
        </section>
      </div>
      <form
        v-if="editing"
        ref="activeForm"
        class="panel editor"
        autocomplete="off"
        aria-label="编辑访问配置"
        @submit.prevent="saveDraft"
      >
        <h3>{{ draft ? '替换草稿' : '创建草稿' }}</h3>
        <p class="muted">
          HTTPS · 443。保存不会修改 DNS、切换访问地址或重载证书。
        </p>
        <p v-if="draft" class="notice">
          保存将替换现有草稿。未选择的新材料使用当前生效配置，不沿用旧草稿。
        </p>
        <div class="fields">
          <label class="control-field">访问 IP 或域名
            <input
              v-model="host"
              type="text"
              maxlength="253"
              required
              spellcheck="false"
              placeholder="如 remote.example.com"
            >
            <small>只填主机名，不含协议和端口。</small>
          </label>
          <label class="control-field">证书链（选填）
            <input ref="certificate" type="file" accept=".pem,.crt,.cer">
            <small>PEM 编码的 .pem、.crt 或 .cer，未选择时复用当前证书。</small>
          </label>
          <label class="control-field">私钥来源
            <select v-model="keyMode">
              <option value="CURRENT">复用当前私钥</option>
              <option value="PRESET" :disabled="!view.presets.length">
                服务器预置私钥{{ view.presets.length ? '' : '（暂无）' }}
              </option>
              <option value="UPLOAD">上传新私钥</option>
            </select>
          </label>
          <label v-if="keyMode === 'PRESET'" class="control-field">预置私钥
            <select v-model="preset" required>
              <option disabled value="">请选择别名</option>
              <option v-for="alias in view.presets" :key="alias" :value="alias">
                {{ alias }}
              </option>
            </select>
          </label>
          <label v-if="keyMode === 'UPLOAD'" class="control-field">私钥文件
            <input ref="privateKey" type="file" accept=".key,.pem" required>
            <small>仅支持未加密的 PEM 私钥。上传后不可查看或下载。</small>
          </label>
        </div>
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <div class="actions">
          <button type="submit" class="primary-button" :disabled="blocked">
            {{ draft ? '保存并替换草稿' : '保存草稿' }}
          </button>
          <button type="button" class="secondary-button" @click="closeEditor">
            取消编辑
          </button>
        </div>
      </form>
      <form
        v-if="confirm"
        ref="activeForm"
        class="panel confirmation"
        autocomplete="off"
        aria-label="确认访问配置操作"
        @submit.prevent="commitConfirmation"
      >
        <template v-if="confirm === 'apply' && draft">
          <h3>{{ domainChange ? '确认切换访问地址' : '确认更新证书' }}</h3>
          <p>
            {{ httpsAddress(view.current.host) }} →
            {{ httpsAddress(draft.host) }}
          </p>
          <p class="muted">
            {{
              domainChange
                ? '请确认已安排维护窗口，用户将需要从新地址重新登录。'
                : '确认后将重载证书。请核对上方的证书指纹和到期时间。'
            }}
          </p>
          <label class="control-field">输入目标地址 {{ draft.host }} 以确认
            <input
              v-model="confirmHost"
              type="text"
              required
              spellcheck="false"
              autocomplete="off"
            >
          </label>
        </template>
        <template v-else-if="confirm === 'restore' && restoreEntry">
          <h3>从历史版本恢复草稿</h3>
          <p>
            将使用
            {{
              httpsAddress(restoreEntry.host)
            }}
            的历史版本替换草稿，当前入口不会改变。
          </p>
          <p class="muted">
            证书指纹：{{ restoreEntry.fingerprint || '待核实' }}
          </p>
        </template>
        <template v-else>
          <h3>撤销当前草稿？</h3>
          <p>当前入口不会改变。</p>
        </template>
        <div class="actions">
          <button
            type="submit"
            class="primary-button"
            :disabled="
              blocked ||
                (confirm === 'apply' &&
                  (!canApply || confirmHost !== draft?.host))
            "
          >
            {{
              confirm === 'apply'
                ? '确认应用'
                : confirm === 'restore'
                  ? '确认恢复为草稿'
                  : '确认撤销'
            }}
          </button>
          <button
            type="button"
            class="secondary-button"
            @click="resetConfirmation"
          >
            取消
          </button>
        </div>
      </form>
      <section class="panel history" aria-label="历史版本">
        <h3>历史版本</h3>
        <p v-if="!view.history.length" class="muted">暂无可恢复的历史版本。</p>
        <div
          v-for="item in view.history"
          :key="item.version"
          class="history-row"
        >
          <div>
            <strong>{{ httpsAddress(item.host) }}</strong>
            <small>记录时间：{{
              item.created_at ? formatApiDateTime(item.created_at) : '未知'
            }}
              · 到期时间：{{
                item.expires_at ? formatApiDateTime(item.expires_at) : '未知'
              }}</small>
            <small>证书指纹：{{ item.fingerprint || '待核实' }}</small>
          </div>
          <button
            type="button"
            class="secondary-button compact-button"
            :disabled="blocked || editing || !!confirm"
            @click="startConfirmation('restore', item.version)"
          >
            恢复为草稿
          </button>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.https-settings {
  display: grid;
  gap: 1rem;
  overflow-wrap: anywhere;
  min-width: 0;
}
.https-settings :is(h2, h3, p) {
  margin: 0;
}
.https-settings h2 {
  font-size: 1.15rem;
  margin-right: auto;
}
.https-settings h3 {
  font-size: 1rem;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
  align-items: center;
}
header.actions,
.history-row {
  justify-content: space-between;
}
.comparison,
.fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1rem;
}
.comparison > .panel {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
  min-width: 0;
}
.comparison .actions {
  margin-top: auto;
  padding-top: 0.45rem;
}
.current {
  border-top: 3px solid var(--fe-brand);
}
.empty-draft {
  display: grid;
  gap: 0.5rem;
  margin: 0.4rem 0;
  padding: 1rem;
  background: var(--fe-surface-soft);
  border-radius: var(--fe-control-radius);
}
.history,
.confirmation,
.editor {
  display: grid;
  min-width: 0;
  gap: 0.9rem;
}
.history-row {
  display: flex;
  align-items: center;
  border-top: 1px solid var(--fe-border);
  gap: 0.75rem;
  padding-top: 0.75rem;
}
.history-row button {
  flex-shrink: 0;
}
.control-field {
  display: grid;
  gap: 0.35rem;
  min-width: 0;
  width: 100%;
}
.control-field :is(input, select) {
  width: 100%;
  min-width: 0;
  max-width: 100%;
}
.control-field small,
.history-row small {
  display: block;
  color: var(--fe-muted);
  font-weight: 400;
}
.confirmation {
  border-color: var(--fe-brand);
}
.https-settings .panel {
  margin: 0;
}
@media (max-width: 950px) {
  .comparison,
  .fields {
    grid-template-columns: minmax(0, 1fr);
  }
  .history-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
