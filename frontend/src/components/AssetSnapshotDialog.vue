<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiError, safeErrorMessage } from '@/api/platform'
import type {
  SnapshotApi,
  VmSnapshot,
  VmSnapshotOperation,
  VmSnapshots,
} from '@/api/snapshots'
import { formatApiDateTime } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { createUuid } from '@/uuid'

const props = defineProps<{
  api: SnapshotApi
  assetId: string
  assetName: string
  vmId: number | null
  userId: string
}>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const purposeInput = ref<HTMLInputElement | null>(null)
const cancelRestore = ref<HTMLButtonElement | null>(null)
const data = ref<VmSnapshots | null>(null)
const creating = ref(false)
const purpose = ref('')
const restoreId = ref<string | null>(null)
const selected = computed(() =>
  data.value?.snapshots.find((s) => s.id === restoreId.value),
)
const confirmed = ref(false)
const reading = ref(false)
const writing = ref(false)
const readError = ref('')
const message = ref('')
const keySlot = `remoteops.snapshot.request.${props.userId}.${props.assetId}`
const pendingId = ref('')
const owner = new AbortController()
let opener: HTMLElement | null = null
let formTrigger: HTMLElement | null = null

const states: Record<VmSnapshotOperation['state'], string> = {
  QUEUED: '已排队',
  ISSUING: '正在提交',
  TRACKING: '执行中',
  VERIFYING: '正在验证',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  UNKNOWN: '结果待核实',
}
const reasons: Record<string, string> = {
  SNAPSHOT_WORKER_UNAVAILABLE:
    '快照执行器不可用，请核对该资产是否已启用快照及执行器状态。',
  SNAPSHOT_TARGET_BUSY: '此资产在关联环境中仍被占用或有任务正在执行，待释放完成后刷新。',
  SNAPSHOT_ASSET_UNREGISTERED: '请核对该 Windows 资产是否已登记，以及当前批准的 RDP 连接是否匹配。',
  SNAPSHOT_ADMISSION_UNAVAILABLE: '无法核实当前登记授权，请核对执行器状态后刷新。',
  SNAPSHOT_INVENTORY_REVIEW_REQUIRED: '此库存资产处于维护或待复核状态。请核对最近一次使用和清理结果，再决定是否解除维护或完成复用复核。',
  SNAPSHOT_BINDING_CHANGED: '资产绑定已变化，请管理员重新核对 VM 身份。',
  SNAPSHOT_NOT_AUTHORIZED: '当前账号无法操作此资产的快照。',
  SNAPSHOT_PERMISSION_REQUIRED: '请核对该 VM 的快照创建和回滚权限。',
  SNAPSHOT_TARGET_NOT_ALLOWED: '该资产尚未纳入快照管理范围。',
  SNAPSHOT_DISK_UNSUPPORTED: '该 VM 的磁盘配置不支持快照。',
  SNAPSHOT_DISK_UNVERIFIED: '请核对该 VM 的磁盘是否都能纳入快照。',
  SNAPSHOT_UNMANAGED_DEVICE: '该 VM 包含平台无法核实的设备。',
  SNAPSHOT_STORAGE_LOW: '快照存储剩余空间不足。',
  SNAPSHOT_STORAGE_UNREADABLE: '无法核实磁盘存储及余量，请检查存储读取权限。',
  SNAPSHOT_VM_BINDING_CHANGED: '快照记录的磁盘或网络绑定与当前 VM 不一致。',
  SNAPSHOT_OWNERSHIP_UNVERIFIED: '无法核实该快照属于当前资产。',
  SNAPSHOT_QUEUE_EXPIRED: '操作排队超时，请刷新后检查资产状态。',
  SNAPSHOT_PVE_TASK_FAILED: 'PVE 任务执行失败，请核对原任务记录。',
  SNAPSHOT_VM_NOT_READY: 'VM 或远程桌面尚未恢复就绪。',
  SNAPSHOT_NOT_FOUND: '所选快照已不可用，请刷新。',
  SNAPSHOT_REQUEST_CONFLICT: '上次请求对应另一组参数。请核对操作记录，再提交本次选择。',
  SNAPSHOT_STORAGE_UNAVAILABLE: '磁盘快照能力或存储余量尚未满足要求。',
  SNAPSHOT_IN_PROGRESS: '已有快照操作占用此资产，请查看操作记录。',
  SNAPSHOT_MAINTENANCE: '平台或资产正在维护。',
}
function reasonLabel(code: string | null, fallback: string): string {
  return code && Object.hasOwn(reasons, code) ? reasons[code]! : fallback
}
function errorLabel(cause: unknown, fallback: string): string {
  return cause instanceof ApiError
    ? reasonLabel(cause.code, safeErrorMessage(cause, fallback))
    : fallback
}
const blocked = computed(
  () =>
    !data.value?.can_operate ||
    Boolean(data.value.active_operation_id) ||
    Boolean(readError.value) ||
    reading.value ||
    writing.value,
)
const active = computed(() =>
  data.value?.operations.find(
    (op) => op.id === data.value?.active_operation_id,
  ),
)
const snapshotPurposes = computed(
  () =>
    new Map(
      data.value?.snapshots.map((snapshot) => [snapshot.id, snapshot.purpose]),
    ),
)

function remember(id: string) {
  pendingId.value = id
  try {
    if (id) sessionStorage.setItem(keySlot, id)
    else sessionStorage.removeItem(keySlot)
  } catch {
    /* The open dialog can still reuse its request ID. */
  }
}
function resetForm() {
  creating.value = false
  restoreId.value = null
  confirmed.value = false
  purpose.value = ''
  void nextTick(() => formTrigger?.isConnected && formTrigger.focus())
}
function choose(snapshot: VmSnapshot | null, event: Event) {
  if (blocked.value) return
  formTrigger = event.currentTarget as HTMLElement
  message.value = ''
  confirmed.value = false
  restoreId.value = snapshot?.id ?? null
  creating.value = !snapshot
  void nextTick(() =>
    (snapshot ? cancelRestore.value : purposeInput.value)?.focus(),
  )
}
async function refresh(): Promise<boolean> {
  if (
    reading.value ||
    writing.value ||
    owner.signal.aborted ||
    !props.api.getVmSnapshots
  )
    return false
  reading.value = true
  try {
    const result = await props.api.getVmSnapshots(props.assetId, owner.signal)
    if (owner.signal.aborted) return false
    data.value = result
    readError.value = ''
    if (
      pendingId.value &&
      result.operations.some((op) => op.id === pendingId.value)
    ) {
      remember('')
      resetForm()
      message.value = ''
    }
    if (restoreId.value && !selected.value) {
      resetForm()
      message.value = '所选快照已不可用，请重新选择。'
    }
    return true
  } catch (cause) {
    if (!owner.signal.aborted)
      readError.value = errorLabel(cause, '读取磁盘快照失败，请刷新重试。')
    return false
  } finally {
    reading.value = false
  }
}
const polling = createBoundedPolling({
  isActive: () =>
    Boolean(
      data.value?.active_operation_id && active.value?.state !== 'UNKNOWN',
    ),
  intervalMs: () => 4000,
  refresh,
})
async function submit() {
  if (blocked.value) return
  const snapshot = selected.value
  const text = purpose.value.trim()
  if (
    creating.value
      ? !text || !props.api.createVmSnapshot
      : !snapshot || !confirmed.value || !props.api.restoreVmSnapshot
  )
    return
  writing.value = true
  message.value = ''
  try {
    const id = pendingId.value || createUuid()
    remember(id)
    const op = creating.value
      ? await props.api.createVmSnapshot!(
          props.assetId,
          { request_id: id, purpose: text },
          owner.signal,
        )
      : await props.api.restoreVmSnapshot!(
          props.assetId,
          snapshot!.id,
          { request_id: id, confirmed: true },
          owner.signal,
        )
    if (owner.signal.aborted) return
    if (op.id !== id) throw new Error()
    remember('')
    if (data.value)
      data.value = {
        ...data.value,
        can_operate: false,
        active_operation_id: op.id,
        operations: [
          op,
          ...data.value.operations.filter((item) => item.id !== op.id),
        ],
      }
    resetForm()
  } catch (cause) {
    if (owner.signal.aborted) return
    if (
      cause instanceof ApiError &&
      cause.status >= 400 &&
      cause.status < 500 &&
      cause.status !== 408
    )
      remember('')
    message.value = errorLabel(cause, '提交结果暂未确认，请刷新操作记录。')
  } finally {
    writing.value = false
    if (!owner.signal.aborted) await polling.refreshManually()
  }
}
onMounted(() => {
  try {
    pendingId.value = sessionStorage.getItem(keySlot) || ''
  } catch {
    /* Storage is optional. */
  }
  opener =
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null
  dialog.value?.showModal()
  polling.start()
  void polling.refreshManually()
})
onBeforeUnmount(() => {
  owner.abort()
  polling.stop()
  dialog.value?.close()
  if (opener?.isConnected) opener.focus()
})
</script>

<template>
  <dialog
    ref="dialog"
    class="modal-card snapshot-dialog"
    aria-labelledby="snapshot-heading"
    @cancel.prevent="emit('close')"
  >
    <header class="snapshot-header">
      <div>
        <h2 id="snapshot-heading">磁盘快照</h2>
        <p>
          {{ assetName }}<span v-if="vmId != null"> · VM {{ vmId }}</span>
        </p>
      </div>
      <button
        type="button"
        class="secondary-button compact-button"
        @click="emit('close')"
      >
        关闭
      </button>
    </header>
    <div class="snapshot-toolbar">
      <button
        type="button"
        class="secondary-button compact-button"
        :disabled="reading || writing"
        @click="polling.refreshManually"
      >
        {{ reading ? '刷新中…' : '刷新记录' }}
      </button>
      <button
        v-if="!creating && !restoreId && api.createVmSnapshot"
        type="button"
        class="primary-button compact-button"
        :disabled="blocked"
        @click="choose(null, $event)"
      >
        创建快照
      </button>
    </div>
    <p v-if="readError" class="form-error" role="alert">{{ readError }}</p>
    <p v-if="data && !data.can_operate" class="notice" role="status">
      {{ reasonLabel(data.reason_code, '该资产当前无法执行快照操作。') }}
    </p>
    <p v-if="message" class="form-error" role="alert">{{ message }}</p>
    <p
      v-if="
        pendingId &&
          !writing &&
          !data?.operations.some((op) => op.id === pendingId)
      "
      class="notice"
      role="status"
    >
      上次提交待确认。可刷新记录，或用原选项重试同一请求。
    </p>
    <form v-if="creating" class="snapshot-form" @submit.prevent="submit">
      <label for="snapshot-purpose">快照用途</label>
      <input
        id="snapshot-purpose"
        ref="purposeInput"
        v-model="purpose"
        required
        maxlength="200"
        placeholder="例如：升级客户端前"
        :disabled="writing"
      >
      <p class="muted">仅保存磁盘状态，不包含内存。</p>
      <div class="form-actions">
        <button
          type="button"
          class="secondary-button"
          :disabled="writing"
          @click="resetForm"
        >
          取消
        </button>
        <button
          type="submit"
          class="primary-button"
          :disabled="blocked || !purpose.trim()"
        >
          {{ writing ? '提交中…' : '提交创建' }}
        </button>
      </div>
    </form>
    <form
      v-else-if="selected"
      class="snapshot-form snapshot-confirm"
      @submit.prevent="submit"
    >
      <h3>恢复快照</h3>
      <dl>
        <dt>目标资产</dt>
        <dd>
          {{ assetName
          }}<template v-if="vmId != null"> · VM {{ vmId }}</template>
        </dd>
        <dt>快照用途</dt>
        <dd>{{ selected.purpose }}</dd>
        <dt>创建时间</dt>
        <dd>{{ formatApiDateTime(selected.created_at) }}</dd>
        <dt>快照编号</dt>
        <dd>{{ selected.id }}</dd>
      </dl>
      <p class="snapshot-warning">
        PVE 将恢复快照中的 VM 配置和磁盘，覆盖快照创建后的更改。如果 Windows 正在运行，当前运行会被中断，随后重新启动。恢复期间暂停分配。
      </p>
      <label class="snapshot-check">
        <input v-model="confirmed" type="checkbox" :disabled="writing">
        我已核对资产与快照，并确认平台外无人使用，可以恢复配置和磁盘
      </label>
      <div class="form-actions">
        <button
          ref="cancelRestore"
          type="button"
          class="secondary-button"
          :disabled="writing"
          @click="resetForm"
        >
          取消
        </button>
        <button
          type="submit"
          class="primary-button danger-button"
          :disabled="blocked || !confirmed"
        >
          {{ writing ? '提交中…' : '确认恢复' }}
        </button>
      </div>
    </form>
    <template v-if="data">
      <section v-if="!creating && !selected" class="snapshot-section">
        <h3>平台快照</h3>
        <p v-if="!data.snapshots.length" class="muted">暂无平台创建的快照。</p>
        <ul v-else>
          <li v-for="item in data.snapshots" :key="item.id">
            <div>
              <strong>{{ item.purpose }}</strong><small>{{ formatApiDateTime(item.created_at) }}</small>
            </div>
            <button
              v-if="api.restoreVmSnapshot"
              class="secondary-button compact-button"
              type="button"
              :disabled="blocked"
              @click="choose(item, $event)"
            >
              恢复
            </button>
          </li>
        </ul>
      </section>
      <section v-if="data.operations.length" class="snapshot-section">
        <h3>最近操作</h3>
        <ul>
          <li v-for="op in data.operations" :key="op.id">
            <div>
              <strong>{{
                op.action === 'CREATE' ? '创建快照' : '恢复快照'
              }}</strong>
              <span
                v-if="snapshotPurposes.has(op.snapshot_id)"
                class="snapshot-operation-purpose"
              >
                · {{ snapshotPurposes.get(op.snapshot_id) }}</span>
              <small>{{ formatApiDateTime(op.created_at) }}</small>
              <small v-if="op.state === 'UNKNOWN'" class="snapshot-warning">请管理员核对原 PVE 任务，资产继续保留。</small>
              <small v-else-if="op.error_code">{{
                reasonLabel(op.error_code, '请管理员核对 PVE 任务和资产状态。')
              }}</small>
            </div>
            <span
              :class="[
                'status-pill',
                {
                  'audit-failure': ['FAILED', 'UNKNOWN'].includes(op.state),
                  'status-configuring': ![
                    'FAILED',
                    'UNKNOWN',
                    'SUCCEEDED',
                  ].includes(op.state),
                },
              ]"
            >{{ states[op.state] }}</span>
          </li>
        </ul>
      </section>
    </template>
  </dialog>
</template>

<style scoped>
.snapshot-dialog {
  color: var(--fe-ink);
  margin: auto;
}
.snapshot-dialog::backdrop {
  background: rgb(17 40 37 / 38%);
}
.snapshot-header,
.snapshot-toolbar,
.snapshot-section li {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.snapshot-header h2,
.snapshot-dialog h3,
.snapshot-dialog p {
  margin: 0;
}
.snapshot-header p,
.snapshot-dialog small,
.snapshot-operation-purpose {
  color: var(--fe-muted);
}
.snapshot-header p,
.snapshot-dialog small {
  margin-top: 4px;
}
.snapshot-toolbar {
  justify-content: flex-end;
  margin: 16px 0 8px;
}
.snapshot-dialog .notice,
.snapshot-dialog .form-error {
  margin-top: 10px;
}
.snapshot-section,
.snapshot-form {
  margin-top: 18px;
}
.snapshot-dialog h3 {
  margin-bottom: 8px;
  font-size: 1rem;
}
.snapshot-section ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.snapshot-section li {
  border-top: 1px solid var(--fe-border);
  padding: 10px 0;
  align-items: center;
}
.snapshot-section li > div {
  min-width: 0;
  overflow-wrap: anywhere;
}
.snapshot-section li > button,
.snapshot-section li > span {
  flex-shrink: 0;
}
.snapshot-dialog small {
  display: block;
}
.snapshot-form {
  padding: 14px;
  border-radius: var(--fe-control-radius);
  background: var(--fe-surface-soft);
}
.snapshot-form label {
  font-weight: 600;
}
.snapshot-form input[type='text'],
.snapshot-form input:not([type]) {
  width: 100%;
  margin: 6px 0;
}
.snapshot-confirm {
  border: 1px solid #e5c0bc;
}
.snapshot-confirm dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 6px 14px;
}
.snapshot-confirm dt {
  color: var(--fe-muted);
}
.snapshot-confirm dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.snapshot-warning {
  color: var(--tone-danger-fg);
}
.snapshot-dialog .snapshot-check {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 12px;
}
.snapshot-check input {
  width: auto;
}
</style>
