<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { SettingsApi, VmCapacityNode, VmCapacityPoint } from '@/api/settings'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { navigate } from '@/router'

const props = defineProps<{ api: SettingsApi; refreshId: number }>()
const nodes = ref<VmCapacityNode[]>([])
const selected = ref('')
const active = computed(() => nodes.value.find(n => n.node === selected.value))
const metrics = computed(() => active.value?.metrics)
const range = ref<24 | 168>(24)
const error = ref('')
const loading = ref(true)
const now = ref(Date.now())
const reasons = new Map([
  ['COUNT', '运行台数已达上限'],
  ['MEMORY', '可用内存不足'],
  ['STORAGE', '目标存储受限'],
  ['CPU', 'CPU 持续高负载'],
  ['BUSY', '正在处理其他开机任务'],
  ['UNCONFIRMED', '节点策略待管理员确认，确认前不会自动关机或按需开机'],
])
function gib(bytes: number) {
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
}
let controller: AbortController | undefined
async function load() {
  if (!props.api.getVmCapacity) return false
  controller?.abort()
  const owner = new AbortController()
  controller = owner
  try {
    const result = await props.api.getVmCapacity(owner.signal)
    if (owner.signal.aborted) return null
    nodes.value = result.nodes
    if (!active.value) selected.value = nodes.value[0]?.node ?? ''
    now.value = Date.now()
    error.value = ''
    return true
  } catch (cause) {
    if (owner.signal.aborted) return null
    error.value = safeErrorMessage(cause, '节点资源状态暂时无法读取。')
    nodes.value = []
    return false
  } finally {
    if (!owner.signal.aborted) loading.value = false
  }
}
const polling = createBoundedPolling({ isActive: () => true, intervalMs: () => 20_000, refresh: load })
onMounted(() => {
  polling.start()
  void polling.refreshManually()
})
watch(() => props.refreshId, () => void polling.refreshManually())
onBeforeUnmount(() => {
  controller?.abort()
  polling.stop()
})
const series = [
  { key: 'running', label: '平台运行台数', unit: ' 台' },
  { key: 'waiting', label: '等待申请', unit: ' 个' },
  { key: 'cpu_percent', label: 'CPU', unit: '%' },
  { key: 'available_bytes', label: '可用内存', unit: ' GiB' },
] as const
const charts = computed(() => {
  const history = active.value?.history ?? []
  const width = range.value === 24 ? 24 : 28
  const bucketMs = range.value * 3600_000 / width
  const since = now.value - width * bucketMs
  const groups = Array.from({ length: width }, () => [] as VmCapacityPoint[])
  for (const point of history) {
    const time = parseApiDateTime(point.bucket_at)?.getTime()
    if (time == null || time < since || time > now.value) continue
    groups[Math.min(width - 1, Math.floor((time - since) / bucketMs))].push(point)
  }
  return series.map(({ key, label, unit }) => {
    const memory = key === 'available_bytes'
    const reduce = memory ? Math.min : Math.max
    const entries = groups.map(points => {
      if (!points.length) return null
      const value = reduce(...points.map(point => point[key]))
      return memory ? value / 1024 ** 3 : value
    })
    const values = entries.filter(v => v !== null)
    const peak = values.length ? reduce(...values) : null
    const format = (v: number | null) => v == null ? '无采样' : `${Number(v.toFixed(1))}${unit}`
    const scale = key === 'cpu_percent' ? 100 : Math.max(1, ...values)
    const bars = entries.map((value, index) => ({
      title: `${formatApiDateTime(new Date(since + index * bucketMs).toISOString())} 起：${format(value)}`,
      value: value == null ? null : 100 * value / scale,
    }))
    return { key, label, caption: `${memory ? '最低' : '峰值'} ${format(peak)}`, bars }
  })
})
</script>

<template>
  <section class="panel node-dashboard" aria-label="PVE 资源总览">
    <header class="panel-heading">
      <h2>PVE 资源总览</h2>
      <select v-if="nodes.length > 1" v-model="selected" aria-label="查看节点">
        <option v-for="node in nodes" :key="node.node" :value="node.node">{{ node.node }}</option>
      </select>
      <a href="/admin/settings" class="link-button" @click.left.exact.prevent="navigate({ name: 'admin-settings' })">资源保护设置</a>
    </header>
    <p v-if="loading" role="status">正在读取节点资源…</p>
    <p v-else-if="error" role="alert" class="form-error">
      {{ error }} <button class="link-button" @click="polling.refreshManually()">重新读取</button>
    </p>
    <p v-else-if="!active" class="muted">暂无节点采样，请核对电源服务及托管范围。</p>
    <template v-else>
      <p class="muted">
        {{ active.node }} · {{ active.sampled_at ? `观测于 ${formatApiDateTime(active.sampled_at)}` : '等待采样' }}
        <span v-if="!metrics"> · 容量暂无法确认，暂停新增开机。</span>
        <strong v-else-if="metrics.reason"> · {{ reasons.get(metrics.reason) ?? '正在核对资源状态' }}</strong>
      </p>
      <dl v-if="metrics" class="node-metrics">
        <div><dt>平台运行 / 上限</dt><dd>{{ metrics.running }} / {{ active.policy.max_running }} 台</dd></div>
        <div><dt>其他运行来宾</dt><dd>{{ metrics.external_running }} 台</dd></div>
        <div><dt>预计可再启动</dt><dd>{{ metrics.slots }} 台</dd></div>
        <div><dt>CPU 使用率</dt><dd>{{ metrics.cpu_percent.toFixed(1) }}%</dd></div>
        <div><dt>可用 / 总内存</dt><dd>{{ gib(metrics.available_bytes) }} / {{ gib(metrics.total_bytes) }}</dd></div>
        <div><dt>宿主机保留</dt><dd>{{ gib(metrics.reserve_bytes) }}</dd></div>
        <div><dt>内存承诺</dt><dd>{{ gib(metrics.committed_bytes) }}</dd></div>
        <div><dt>存储池最高使用率</dt><dd>{{ metrics.storage_percent == null ? '待确认' : `${metrics.storage_percent.toFixed(1)}%` }}</dd></div>
      </dl>
      <p v-if="metrics" class="muted">余量按 8 GiB 规格估算，实际开机还需核对资产配置和所在存储池。</p>
      <div class="queue-summary">
        <a href="/admin/workspaces" @click.left.exact.prevent="navigate({name:'admin-dashboard'})">在用 {{ active.in_use }} 台</a>
        <a href="/admin/resources" @click.left.exact.prevent="navigate({name:'admin-resources'})">待关机 {{ active.idle }} 台</a>
        <span>启动准备中 {{ active.starting }} 台</span>
        <span>等待申请 {{ active.waiting }} 个</span>
      </div>
      <div class="panel-heading">
        <h3>容量趋势</h3>
        <div role="group" aria-label="容量趋势范围">
          <button
            v-for="hours in ([24,168] as const)" :key="hours" type="button"
            class="compact-button" :class="range === hours ? 'primary-button' : 'secondary-button'"
            :aria-pressed="range === hours" @click="range = hours"
          >
            {{ hours === 24 ? '24 小时' : '7 天' }}
          </button>
        </div>
      </div>
      <p v-if="!active.history.length" class="muted">暂未积累趋势数据。</p>
      <template v-else>
        <div class="node-charts">
          <figure v-for="chart in charts" :key="chart.key">
            <figcaption>{{ chart.label }} <strong>{{ chart.caption }}</strong></figcaption>
            <div class="bars" role="img" :aria-label="`${chart.label}，${chart.caption}`">
              <span
                v-for="(bar, i) in chart.bars" :key="i" :title="bar.title"
                :class="{ missing: bar.value === null }" :style="{ height: `${bar.value ?? 0}%` }"
              />
            </div>
          </figure>
        </div>
        <p class="muted">从左至右为最近 {{ range === 24 ? '24 小时，每小时' : '7 天，每 6 小时' }}一组。灰线表示没有样本。</p>
      </template>
    </template>
  </section>
</template>

<style scoped>
.node-dashboard { min-width: 0; }
.node-dashboard .panel-heading, .node-dashboard figcaption, .queue-summary { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.node-dashboard select { max-width: 100%; }
.node-dashboard a { color:var(--fe-brand-strong); text-underline-offset:3px; }
.node-dashboard [role="group"] { display:flex; gap:6px; }
.node-metrics,.node-charts { display:grid; gap:16px; grid-template-columns:repeat(4,minmax(0,1fr)); }
.node-charts { margin-bottom:10px; }
@media (max-width:1200px) { .node-metrics,.node-charts { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .node-charts { grid-template-columns:1fr; } }
@media (max-width:360px) { .node-metrics { grid-template-columns:1fr; } }
.node-metrics dt { font-size:var(--text-sm); color:var(--fe-muted); }
.node-metrics dd { font-weight:600; margin:4px 0 0; }
.queue-summary { justify-content:start; gap:8px 20px; border-block:1px solid var(--fe-border); margin-block:14px; padding-block:10px; }
.node-charts figure { margin:0; font-size:var(--text-sm); }
.bars { display:flex; gap:2px; height:64px; align-items:end; margin-top:8px; }
.bars span { min-height:2px; flex:1; background:var(--fe-brand); border-radius:2px 2px 0 0; }
.bars .missing { background:var(--fe-border); }
</style>
