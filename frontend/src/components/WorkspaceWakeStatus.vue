<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { safeErrorMessage, type PlatformApi, type WorkspaceWakeRequest } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{
  api: PlatformApi
  item: WorkspaceWakeRequest
  stale?: boolean
}>()
const emit = defineEmits<{ cancelled: []; refresh: [] }>()
const working = ref(false)
const error = ref('')
let owner: AbortController | undefined
const pending = computed(() => props.item.state === 'STARTING')
const inQueue = computed(() => ['QUEUED', 'RECLAIMING'].includes(props.item.stage ?? ''))
// Only show operator-safe categories; the network response may refer to an
// asset which was never leased by this user.
function networkFailure(reason: string): string {
  switch (reason) {
    case 'NETWORK_TIMEOUT':
    case 'DHCP_PENDING': return '未能及时获取网络地址，请稍后重新申请或联系管理员。'
    case 'RDP_NOT_READY': return '远程桌面尚未就绪，请稍后重新申请。'
    case 'AGENT_DISABLED':
    case 'AGENT_UNAVAILABLE':
    case 'VM_OFFLINE':
    case 'PVE_UNAVAILABLE': return '暂时无法读取虚拟机的网络状态，请稍后重试或联系管理员。'
    case 'RETRY_PAUSED': return '自动唤醒已暂停，请联系管理员检查。'
    default: return '工作空间网络未通过核对，请联系管理员检查。'
  }
}
const title = computed(() => {
  if (props.item.state === 'CHECK_REQUIRED') return 'Windows 启动超时，结果待核对，请联系管理员。'
  if (props.item.state === 'FAILED') return props.item.network_reason
    ? networkFailure(props.item.network_reason) : '工作空间准备未完成，请核对申请状态后重试。'
  switch (props.item.stage) {
    case 'QUEUED': return '正在等待可用资源'
    case 'RECLAIMING': return '正在回收空闲资源'
    case 'WAIT_AGENT': return '正在等待 Windows 网络服务响应'
    case 'WAIT_DHCP': return '正在等待网络地址分配'
    case 'SWITCHING': return '当前资产网络暂不可用，正在尝试其他可用资产'
    case 'WAIT_RDP': return '正在等待远程桌面就绪'
    default: return '正在启动 Windows，远程桌面就绪后可在此进入。'
  }
})
const reasons = new Map([
  ['COUNT', '当前运行数量已达上限。'],
  ['MEMORY', '当前可用内存不足。'],
  ['CPU', '当前服务器负载较高。'],
  ['STORAGE', '正在等待存储资源恢复。'],
  ['BUSY', '正在处理前面的启动任务。'],
  ['UNCONFIRMED', '管理员尚未确认资源策略。'],
])
async function cancel() {
  const { request_id, cancellable } = props.item
  if (!pending.value || !cancellable || !props.api.cancelWakeRequest || working.value || props.stale) return
  const controller = new AbortController()
  owner = controller
  working.value = true
  error.value = ''
  try {
    const result = await props.api.cancelWakeRequest(request_id, controller.signal)
    if (controller.signal.aborted) return
    if (result?.cancelled !== true) throw new Error()
    emit('cancelled')
  } catch (cause) {
    if (controller.signal.aborted) return
    error.value = safeErrorMessage(cause, '取消结果暂未确认，请刷新或前往“我的会话”核对。')
    emit('refresh')
  } finally {
    if (!controller.signal.aborted) working.value = false
  }
}
watch([() => props.api, () => props.item.request_id], () => {
  owner?.abort()
  working.value = false
  error.value = ''
}, { flush: 'sync' })
onBeforeUnmount(() => owner?.abort())
</script>

<template>
  <section class="notice wake-status" aria-label="工作空间准备进度">
    <div role="status">
      <strong v-if="item.environment_name">{{ item.environment_name }} · </strong>
      <strong>{{ title }}</strong>
      <p v-if="item.switched && item.stage !== 'SWITCHING'">已改用当前环境的另一台资产。</p>
      <p v-if="pending && inQueue">
        <span v-if="item.stage === 'QUEUED'">{{ reasons.get(item.reason ?? '') ?? '正在核对资源状态。' }}</span>
        <span v-if="item.ahead != null && item.ahead > 0">前方还有 {{ item.ahead }} 个申请。</span>
        资源就绪后会自动继续，无需重复提交。
      </p>
      <p v-if="pending" class="muted">
        <template v-if="item.deadline_at">
          {{ inQueue ? '排队截止' : '准备截止' }} {{ formatApiDateTime(item.deadline_at) }} ·
        </template>
        取得租约后开始计时
      </p>
    </div>
    <button
      v-if="pending && item.cancellable && api.cancelWakeRequest"
      type="button"
      class="secondary-button compact-button"
      :disabled="working || stale"
      @click="cancel"
    >
      {{ working ? '取消中…' : '取消申请' }}
    </button>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p>
  </section>
</template>

<style scoped>
.wake-status { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.wake-status > div { flex: 1 1 16rem; min-width: 0; overflow-wrap: anywhere; }
.wake-status p { margin: 4px 0 0; }
.wake-status .form-error { flex-basis: 100%; }
</style>
