<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { SettingsApi, VmCapacityNode, VmCapacityPolicy } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{ api: SettingsApi; idleMinutes?: number }>()
const nodes = ref<VmCapacityNode[]>([])
const selected = ref<VmCapacityNode | null>(null)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const needsReadback = ref(false)
const form = ref<VmCapacityPolicy | null>(null)
let owner: AbortController | undefined
const fields: { key: keyof VmCapacityPolicy; label: string; suffix: string; min: number; max: number }[] = [
  { key: 'max_running', label: '平台同时运行上限', suffix: '台', min: 1, max: 256 },
  { key: 'reserve_gib', label: '宿主机最低预留', suffix: 'GiB', min: 1, max: 4096 },
  { key: 'reserve_percent', label: '宿主机预留比例', suffix: '%', min: 1, max: 80 },
  { key: 'overhead_mib', label: '每台虚拟化开销', suffix: 'MiB', min: 0, max: 8192 },
  { key: 'cpu_pause', label: 'CPU 暂停阈值', suffix: '%', min: 1, max: 100 },
  { key: 'cpu_resume', label: 'CPU 恢复阈值', suffix: '%', min: 1, max: 100 },
  { key: 'cpu_seconds', label: 'CPU 持续超限', suffix: '秒', min: 10, max: 600 },
  { key: 'storage_pause', label: '存储暂停阈值', suffix: '%', min: 1, max: 100 },
  { key: 'storage_resume', label: '存储恢复阈值', suffix: '%', min: 1, max: 100 },
  { key: 'pressure_idle_minutes', label: '资源紧张时空闲关机', suffix: '分钟', min: 1, max: 1440 },
  { key: 'queue_minutes', label: '资源等待上限', suffix: '分钟', min: 1, max: 10 },
]
const metrics = computed(() => selected.value?.metrics)
const valid = computed(() => {
  const draft = form.value
  return draft && fields.every(({key,min,max}) => Number.isInteger(draft[key]) && draft[key] >= min && draft[key] <= max)
})
const preview = computed(() => {
  const draft = form.value
  const sample = metrics.value
  if (!draft || !sample || !selected.value || !valid.value) return null
  const gib = 1024 ** 3
  const reserve = Math.max(draft.reserve_gib, Math.ceil(sample.total_bytes / gib * draft.reserve_percent / 100))
  const demand = 8 + draft.overhead_mib / 1024
  const delta = (draft.overhead_mib - selected.value.policy.overhead_mib) / 1024
  const committed = sample.committed_bytes / gib + Math.max(0, delta) * (sample.running + sample.external_running)
  const count = Math.max(0, draft.max_running - sample.running)
  const memory = Math.max(0, Math.floor((Math.min(sample.total_bytes / gib - committed, sample.available_bytes / gib) - reserve) / demand))
  return { reserve, count, memory, slots: Math.min(count, memory) }
})
const available = computed(() => {
  if (!metrics.value) return '待确认'
  const bytes = metrics.value.available_bytes - metrics.value.reserve_bytes
  return `${Math.max(0, bytes / 1024 ** 3).toFixed(1)} GiB`
})
function choose(node: VmCapacityNode) {
  selected.value = node
  form.value = { ...node.policy }
  needsReadback.value = false
  error.value = notice.value = ''
}
async function load() {
  if (!props.api.getVmCapacity) return
  owner?.abort()
  const request = new AbortController()
  owner = request
  busy.value = true
  error.value = ''
  try {
    const result = await props.api.getVmCapacity(request.signal)
    if (request.signal.aborted) return
    nodes.value = result.nodes
    const next = result.nodes.find(item => item.node === selected.value?.node) ?? result.nodes[0]
    if (next) choose(next)
    else selected.value = null
  } catch (cause) {
    if (!request.signal.aborted) {
      nodes.value = []
      selected.value = null
      error.value = safeErrorMessage(cause, '资源保护策略暂不可用。')
    }
  } finally {
    if (!request.signal.aborted) busy.value = false
  }
}
async function save() {
  if (!selected.value || !form.value || !props.api.updateVmCapacity || busy.value || !metrics.value || needsReadback.value) return
  if (!valid.value || (props.idleMinutes && form.value.pressure_idle_minutes > props.idleMinutes)) {
    error.value = '请核对各项整数范围，资源紧张时关机等待不能长于常规空闲等待时间。'
    return
  }
  if (form.value.cpu_resume >= form.value.cpu_pause || form.value.storage_resume >= form.value.storage_pause) {
    error.value = '恢复阈值必须低于暂停阈值。'
    return
  }
  busy.value = true
  error.value = notice.value = ''
  const request = new AbortController()
  owner = request
  try {
    const result = await props.api.updateVmCapacity({ node: selected.value.node, revision: selected.value.revision, policy: { ...form.value } }, request.signal)
    if (request.signal.aborted) return
    if (result.node !== selected.value.node || result.revision !== selected.value.revision + 1) throw new Error()
    nodes.value = nodes.value.map(node => node.node === result.node ? result : node)
    choose(result)
    notice.value = 'PVE 资源保护策略已保存，等待下一轮观测确认。'
  } catch (cause) {
    if (request.signal.aborted) return
    needsReadback.value = true
    error.value = safeErrorMessage(cause, '保存资源保护策略失败，请重新载入后重试。')
  } finally {
    if (!request.signal.aborted) busy.value = false
  }
}
onMounted(load)
onBeforeUnmount(() => owner?.abort())
</script>

<template>
  <section class="panel vm-capacity-settings" aria-labelledby="vm-capacity-title">
    <div class="panel-heading">
      <div><h2 id="vm-capacity-title">PVE 资源保护</h2><p class="muted">按节点限制冷启动、排队和资源占用。降低上限不会强制关闭正在运行的 VM。</p></div>
      <button class="secondary-button" type="button" :disabled="busy" @click="load">重新载入</button>
    </div>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="!nodes.length && busy" role="status" class="muted">正在读取 PVE 资源观测…</p>
    <p v-else-if="!nodes.length && !error" class="muted">暂无节点，请核对电源服务和已授权资产。</p>
    <div v-if="nodes.length" class="vm-capacity-layout">
      <nav class="vm-capacity-nodes" aria-label="PVE 节点">
        <button v-for="node in nodes" :key="node.node" type="button" :disabled="busy || needsReadback" :aria-pressed="selected?.node === node.node" :class="{ selected: selected?.node === node.node }" @click="choose(node)">
          {{ node.node }}<small>{{ node.metrics ? `${node.metrics.running} 台运行 · ${node.metrics.cpu_percent.toFixed(1)}% CPU` : '等待观测' }}</small>
        </button>
      </nav>
      <div v-if="selected && form" class="vm-capacity-detail">
        <p class="muted">最近观测：{{ selected.sampled_at ? formatApiDateTime(selected.sampled_at) : '暂无' }} · 扣除宿主预留后的可用内存：{{ available }}</p>
        <p v-if="!metrics" class="notice">缺少最新观测，请等待采样后重新载入。暂不允许保存。</p>
        <p v-if="!selected.revision" class="notice">节点保护策略尚未核准。确认前不会自动关机或按需开机，请先核对预设值。</p>
        <dl v-if="metrics" class="vm-capacity-metrics">
          <div><dt>运行中</dt><dd>{{ metrics.running }} / {{ selected.policy.max_running }} 台</dd></div>
          <div><dt>正在使用</dt><dd>{{ selected.in_use }} 台</dd></div>
          <div><dt>等待申请</dt><dd>{{ selected.waiting }} 个</dd></div>
          <div><dt>可用内存</dt><dd>{{ (metrics.available_bytes / 1024 ** 3).toFixed(1) }} GiB</dd></div>
          <div><dt>CPU</dt><dd>{{ metrics.cpu_percent.toFixed(1) }}%</dd></div>
          <div><dt>存储</dt><dd>{{ metrics.storage_percent == null ? '待确认' : `${metrics.storage_percent.toFixed(1)}%` }}</dd></div>
        </dl>
        <form class="vm-capacity-form" @submit.prevent="save">
          <label v-for="field in fields" :key="field.key" class="control-field">
            <span>{{ field.label }}（{{ field.suffix }}）</span>
            <input v-model.number="form[field.key]" :name="field.key" type="number" :min="field.min" :max="field.key === 'pressure_idle_minutes' ? idleMinutes ?? field.max : field.max" step="1" :disabled="busy || needsReadback || !metrics" required>
            <small v-if="form[field.key] !== selected.policy[field.key]">当前值 {{ selected.policy[field.key] }} {{ field.suffix }}</small>
          </label>
          <div v-if="preview" class="full-width notice" role="status">
            <strong>策略预览 · 8 GiB 规格预计可新增 {{ preview.slots }} 台</strong>
            <p>按数量剩余 {{ preview.count }} 台，按内存剩余 {{ preview.memory }} 台。预留至少 {{ preview.reserve }} GiB。</p>
            <small>按当前快照估算。每次只启动一台，实际派发还会核对在途任务、CPU 和目标存储。</small>
          </div>
          <button class="primary-button" type="submit" :disabled="busy || !metrics || needsReadback || !api.updateVmCapacity">{{ selected.revision ? '保存节点策略' : '确认并启用节点策略' }}</button>
        </form>
      </div>
    </div>
  </section>
</template>

<style scoped>
.vm-capacity-settings .panel-heading { flex-wrap: wrap; gap: 10px; }
.vm-capacity-settings .panel-heading > div { flex: 1 1 26rem; }
.vm-capacity-settings .panel-heading button { flex-shrink: 0; }
.vm-capacity-layout { display:grid; grid-template-columns: 12rem minmax(0,1fr); gap:1rem; }
.vm-capacity-nodes { display:grid; align-content:start; gap:.5rem; }
.vm-capacity-nodes button { text-align:left; padding:.65rem .75rem; border:1px solid var(--fe-border); border-radius:var(--fe-control-radius); background:var(--fe-surface); color:var(--fe-ink); }
.vm-capacity-nodes button.selected { border-color:var(--fe-brand); background:var(--fe-brand-soft); }
.vm-capacity-nodes small { display:block; margin-top:.25rem; color:var(--fe-muted); }
.vm-capacity-nodes button { overflow-wrap:anywhere; }
.vm-capacity-detail, .vm-capacity-form .control-field { min-width:0; width:100%; }
.vm-capacity-form .notice p { margin:4px 0; }
.vm-capacity-metrics { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:.75rem; margin:0 0 1rem; }
.vm-capacity-metrics div { padding:.65rem; border:1px solid var(--fe-border); border-radius:var(--fe-control-radius); }
.vm-capacity-metrics dt { color:var(--fe-muted); font-size:.8rem; }.vm-capacity-metrics dd { margin:.2rem 0 0; font-weight:600; }
.vm-capacity-form { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:.75rem; }.vm-capacity-form label { display:grid; gap:.25rem; color:var(--fe-text-secondary); font-size:.85rem; }.vm-capacity-form input { width:100%; }.vm-capacity-form small { color:var(--fe-muted); }.vm-capacity-form button { grid-column:1/-1; justify-self:start; }
@media (max-width:1050px) { .vm-capacity-layout { grid-template-columns:1fr; } .vm-capacity-form { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .vm-capacity-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } .vm-capacity-form { grid-template-columns:1fr; } }
</style>
