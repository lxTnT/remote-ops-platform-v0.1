<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ApiError,
  safeErrorMessage,
  type PlatformApi,
  type WorkspaceBindingHistory,
  type WorkspaceInstanceAdmin,
  type WorkspaceRebindOptions,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { createUuid } from '@/uuid'

const props = defineProps<{
  api: PlatformApi
  instance: WorkspaceInstanceAdmin
  initialTab: 'replace' | 'history'
}>()
const emit = defineEmits<{
  close: []
  updated: [instance: WorkspaceInstanceAdmin]
}>()
const tab = ref(props.initialTab)
const panel = ref<HTMLElement | null>(null)
const options = ref<WorkspaceRebindOptions | null>(null)
const history = ref<WorkspaceBindingHistory | null>(null)
const selection = ref('')
const confirmed = ref(false)
const loading = ref(false)
const historyLoading = ref(false)
const saving = ref(false)
const error = ref('')
const historyError = ref('')
const notice = ref('')
let key = createUuid()
let generation = 0
let historyGeneration = 0
let alive = true
let returnFocus: HTMLElement | null = null
const selected = computed(() =>
  options.value?.items.find(
    (x) => x.guacamole_connection_id === selection.value,
  ),
)
const current = computed(() => options.value?.current ?? props.instance)
const reasons: Record<string, string> = {
  INSTANCE_NOT_IN_MAINTENANCE: '请先按正常流程将工作空间置于维护状态。',
  WORKSPACE_IN_USE: '资源仍有租约、连接或待完成的释放事实，暂不能更换。',
  RESOURCE_ONBOARDING_IN_PROGRESS:
    '旧目标或新目标正在进行其他维护，请等待该操作完成。',
  WORKSPACE_CONFIGURATION_MAINTENANCE: '当前处于系统维护窗口，暂不能更换。',
  RESOURCE_BINDING_CHANGED: '资源或所选目标已变化，请重新读取目标后确认。',
  RESOURCE_REGISTRATION_SOURCE_CHANGED:
    '批准来源已变化，请重新读取目标后确认。',
  SOURCE_CHANGED: '批准来源已变化，请重新读取目标后确认。',
  CATALOG_OPTION_SOURCE_UNAVAILABLE: '当前没有有效的已批准资源来源。',
  REBIND_OLD_TARGET_NOT_DECLARED: '旧目标尚未在当前声明中，请先完成受控准备。',
  REBIND_TARGET_NOT_APPROVED: '新目标必须是已批准、不同的虚拟机和连接。',
  WORKSPACE_INSTANCE_CONFLICT: '目标已被其他资源占用，请重新选择。',
  REBIND_IDEMPOTENCY_CONFLICT: '该提交标识已有不同请求，请重新读取目标。',
  TARGET_CHANGED: '目标或证书政策不再适用于当前归属，请重新读取。',
  NO_APPROVED_UNBOUND_TARGETS: '没有已批准且未绑定的新目标，请先完成受控准备。',
}
function message(value: unknown, fallback: string): string {
  return value instanceof ApiError
    ? (reasons[value.code] ?? safeErrorMessage(value, fallback))
    : fallback
}
async function loadOptions(offset = 0): Promise<void> {
  const token = ++generation
  const id = props.instance.id
  loading.value = true
  error.value = ''
  try {
    if (!props.api.getWorkspaceRebindOptions) throw new Error('not available')
    const result = await props.api.getWorkspaceRebindOptions(id, {
      offset,
      limit: 50,
    })
    if (!alive || token !== generation || props.instance.id !== id) return
    if (result.current.id !== id) throw new Error('identity mismatch')
    options.value = result
    selection.value = ''
    confirmed.value = false
    key = createUuid()
  } catch (value) {
    if (alive && token === generation) {
      options.value = null
      error.value = message(value, '目标读取失败，请重试。')
    }
  } finally {
    if (alive && token === generation) loading.value = false
  }
}
async function loadHistory(offset = 0): Promise<void> {
  const token = ++historyGeneration
  const id = props.instance.id
  historyLoading.value = true
  historyError.value = ''
  try {
    if (!props.api.getWorkspaceBindingHistory) throw new Error('not available')
    const result = await props.api.getWorkspaceBindingHistory(id, {
      offset,
      limit: 20,
    })
    if (alive && token === historyGeneration && props.instance.id === id)
      history.value = result
  } catch (value) {
    if (alive && token === historyGeneration)
      historyError.value = message(value, '绑定历史读取失败，请重试。')
  } finally {
    if (alive && token === historyGeneration) historyLoading.value = false
  }
}
watch(
  () => props.instance.id,
  () => {
    notice.value = ''
    options.value = null
    history.value = null
    selection.value = ''
    confirmed.value = false
    void loadOptions()
    void loadHistory()
  },
  { immediate: true },
)
watch(selection, () => {
  confirmed.value = false
  key = createUuid()
})
async function save(): Promise<void> {
  const target = selected.value
  const source = options.value
  if (
    saving.value ||
    loading.value ||
    !confirmed.value ||
    !target ||
    !source?.expected_binding_marker ||
    !source.source_version_marker ||
    !props.api.rebindWorkspaceInstance
  )
    return
  const id = props.instance.id
  const token = generation
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await props.api.rebindWorkspaceInstance(id, {
      idempotency_key: key,
      expected_binding_marker: source.expected_binding_marker,
      rdp_source_version_marker: source.source_version_marker,
      pve_selection_marker: target.pve_selection_marker,
      proxmox_node: target.proxmox_node,
      proxmox_vm_id: target.proxmox_vm_id,
      guacamole_connection_id: target.guacamole_connection_id,
    })
    if (!alive || props.instance.id !== id || token !== generation) return
    if (result.current.id !== id) throw new Error('identity mismatch')
    options.value = { ...source, current: result.current }
    emit('updated', result.current)
    notice.value = result.idempotent_replay
      ? '已返回原更换记录，下面显示当前资源；原记录不代表当前就绪。'
      : '已更换绑定，保持维护状态；请刷新并复核后按正常流程使用。'
    void loadOptions()
    void loadHistory()
  } catch (value) {
    if (alive && props.instance.id === id && token === generation)
      error.value = message(
        value,
        '提交结果暂不可确认；保留本次选择，重试将核对原记录。',
      )
  } finally {
    if (alive && props.instance.id === id) saving.value = false
  }
}
function close(): void {
  if (!saving.value) emit('close')
}
function keyboard(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
    return
  }
  if (event.key !== 'Tab' || !panel.value) return
  const controls = Array.from(
    panel.value.querySelectorAll<HTMLElement>(
      'button:not(:disabled), select:not(:disabled), input:not(:disabled), [tabindex="0"]',
    ),
  )
  const first = controls[0],
    last = controls.at(-1)
  if (
    event.shiftKey &&
    (document.activeElement === first || document.activeElement === panel.value)
  ) {
    event.preventDefault()
    last?.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first?.focus()
  }
}
onMounted(() => {
  returnFocus =
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null
  void nextTick(() => panel.value?.focus())
})
onBeforeUnmount(() => {
  alive = false
  generation += 1
  historyGeneration += 1
  if (returnFocus?.isConnected) returnFocus.focus()
})
</script>

<template>
  <div class="modal-backdrop" @keydown="keyboard">
    <section
      ref="panel"
      class="resource-modal rebind-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="rebind-title"
      tabindex="-1"
    >
      <header class="section-heading">
        <h2 id="rebind-title">{{ instance.vm_name }} · 目标维护</h2>
        <button
          class="secondary-button"
          type="button"
          :disabled="saving"
          @click="close"
        >
          关闭
        </button>
      </header>
      <nav class="form-actions" aria-label="目标维护视图">
        <button
          type="button"
          class="secondary-button"
          :aria-pressed="tab === 'replace'"
          @click="tab = 'replace'"
        >
          更换已准备目标
        </button>
        <button
          type="button"
          class="secondary-button"
          :aria-pressed="tab === 'history'"
          @click="tab = 'history'"
        >
          绑定历史
        </button>
      </nav>
      <p v-if="notice" class="notice" role="status">{{ notice }}</p>
      <div v-if="tab === 'replace'">
        <p>
          保持实例、业务名称和原归属，不修改凭据。更换后仍为维护状态，连接按正常申请流程完成。
        </p>
        <dl class="binding-comparison">
          <dt>当前目标</dt>
          <dd>
            {{ current.proxmox_node }} / VM {{ current.proxmox_vm_id }} /
            {{ current.guacamole_connection_id || '未登记连接' }}
          </dd>
          <dt>{{ current.linked_environment_ids ? '保持关联环境' : '保持归属' }}</dt>
          <dd>
            {{ current.linked_environment_ids
              ? `${current.linked_environment_ids.length} 个环境`
              : current.assignment_type === 'POOL' ? '原共享池' : '原专属环境' }}
          </dd>
        </dl>
        <button
          type="button"
          class="secondary-button"
          :disabled="saving || loading"
          @click="loadOptions()"
        >
          重新读取目标
        </button>
        <p v-if="loading" role="status">正在读取批准来源和可选目标…</p>
        <p
          v-else-if="
            options &&
            (options.availability === 'UNAVAILABLE' || !options.items.length)
          "
          role="status"
        >
          {{
            reasons[options.reason || 'NO_APPROVED_UNBOUND_TARGETS'] ||
            '当前暂不能更换目标，请稍后重新读取。'
          }}
        </p>
        <form v-else-if="options" @submit.prevent="save">
          <label for="rebind-target">新目标</label>
          <select id="rebind-target" v-model="selection" :disabled="saving">
            <option value="">请选择已批准未绑定目标</option>
            <option
              v-for="item in options.items"
              :key="item.guacamole_connection_id"
              :value="item.guacamole_connection_id"
            >
              {{ item.proxmox_node }} / VM {{ item.proxmox_vm_id }} ·
              {{ item.vm_name }} · {{ item.guacamole_connection_id }}
            </option>
          </select>
          <div v-if="options.total > options.limit" class="form-actions">
            <button
              type="button"
              :disabled="saving || options.offset === 0"
              @click="loadOptions(Math.max(0, options.offset - options.limit))"
            >
              上一页目标</button
            ><span
              >{{ options.offset + 1 }}–{{
                options.offset + options.items.length
              }}
              / {{ options.total }}</span
            ><button
              type="button"
              :disabled="
                saving || options.offset + options.items.length >= options.total
              "
              @click="loadOptions(options.offset + options.limit)"
            >
              下一页目标
            </button>
          </div>
          <dl v-if="selected" class="binding-comparison">
            <dt>更换为</dt>
            <dd>
              {{ selected.proxmox_node }} / VM {{ selected.proxmox_vm_id }} /
              {{ selected.guacamole_connection_id }}
            </dd>
            <dt>更换后</dt>
            <dd>保持维护，旧状态观察和复用确认失效；业务名称及归属不变。</dd>
          </dl>
          <label class="rebind-confirm"
            ><input
              v-model="confirmed"
              type="checkbox"
              :disabled="saving || !selected"
            />我已核对旧、新目标及保持的归属</label
          >
          <button
            class="primary-button"
            type="submit"
            :disabled="
              saving ||
              loading ||
              !confirmed ||
              !selected ||
              options.availability !== 'AVAILABLE'
            "
          >
            {{ saving ? '正在提交…' : '确认更换并保持维护' }}
          </button>
        </form>
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      </div>
      <div v-else>
        <p v-if="historyLoading" role="status">正在读取绑定历史…</p>
        <p v-if="historyError" class="form-error" role="alert">
          {{ historyError }}
          <button type="button" @click="loadHistory()">重试</button>
        </p>
        <p v-else-if="history && !history.items.length">
          暂无受控绑定变更记录。旧租约缺少可信快照时显示“原目标未记录”。
        </p>
        <ol v-else-if="history" class="binding-history">
          <li v-for="record in history.items" :key="record.id">
            <p>
              {{ formatApiDateTime(record.occurred_at) }} ·
              {{ record.actor_name || '管理员' }} · 更换资源
            </p>
            <p>
              旧：{{ record.before.proxmox_node }} / VM
              {{ record.before.proxmox_vm_id }} /
              {{ record.before.guacamole_connection_id }}
            </p>
            <p>
              新：{{ record.after.proxmox_node }} / VM
              {{ record.after.proxmox_vm_id }} /
              {{ record.after.guacamole_connection_id }}
            </p>
          </li>
        </ol>
        <div
          v-if="history && history.total > history.limit"
          class="form-actions"
        >
          <button
            type="button"
            :disabled="historyLoading || history.offset === 0"
            @click="loadHistory(Math.max(0, history.offset - history.limit))"
          >
            较新记录</button
          ><span>{{ history.total }} 条</span
          ><button
            type="button"
            :disabled="
              historyLoading ||
              history.offset + history.items.length >= history.total ||
              history.offset + history.limit > 100
            "
            @click="loadHistory(history.offset + history.limit)"
          >
            较早记录
          </button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.rebind-dialog {
  width: min(760px, calc(100vw - 32px));
  max-height: 88vh;
  overflow: auto;
  padding: 24px;
  border-radius: 12px;
  background: var(--surface, #fff);
  color: var(--text, #182332);
}
.binding-comparison {
  display: grid;
  grid-template-columns: 88px minmax(0, 1fr);
  gap: 12px;
  margin: 20px 0;
}
.binding-comparison dd {
  margin: 0;
  overflow-wrap: anywhere;
}
select {
  display: block;
  width: 100%;
  margin: 8px 0 16px;
  padding: 10px;
}
.rebind-confirm {
  display: flex;
  gap: 8px;
  align-items: start;
  margin: 20px 0;
}
.binding-history {
  padding-left: 24px;
}
.binding-history li {
  padding-block: 10px;
  overflow-wrap: anywhere;
  border-bottom: 1px solid #dbe1e8;
}
</style>
